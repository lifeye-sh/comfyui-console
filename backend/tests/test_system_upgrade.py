"""系统升级功能回归测试：权限隔离、版本检测降级、在途预检、自动备份与 Updater 状态机。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import Batch, FreeCanvasBoard, FreeCanvasTimeline, FreeCanvasTimelineRender, GenerationType, ShortDramaProject, Task, User
from app.services import upgrade_service

client = TestClient(app)


def _login(username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _ensure_normal_user() -> str:
    with SessionLocal() as db:
        u = db.query(User).filter(User.username == "upgrade_regular_user").first()
        if not u:
            from app.core.security import hash_password

            u = User(
                username="upgrade_regular_user",
                password_hash=hash_password("pass12345"),
                role="user",
                status="active",
            )
            db.add(u)
            db.commit()
    return "upgrade_regular_user"


def _load_updater_module():
    path = Path(__file__).resolve().parents[2] / "updater" / "app.py"
    spec = importlib.util.spec_from_file_location("comfyui_updater_app", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_upgrade_endpoints_require_admin() -> None:
    uname = _ensure_normal_user()
    user_hdr = _login(uname, "pass12345")
    for method, url in (
        ("GET", "/api/v2/system/upgrade/summary"),
        ("GET", "/api/v2/system/upgrade/releases"),
        ("GET", "/api/v2/system/upgrade/preflight"),
        ("GET", "/api/v2/system/upgrade/status"),
        ("POST", "/api/v2/system/upgrade/start"),
        ("POST", "/api/v2/system/upgrade/rollback"),
        ("PATCH", "/api/v2/system/upgrade/config"),
    ):
        resp = client.request(method, url, headers=user_hdr, json={"target_version": "0.5.0"})
        assert resp.status_code == 403, f"{method} {url} -> {resp.status_code}"


def test_release_check_intersection_and_github_fallback(monkeypatch) -> None:
    upgrade_service.invalidate_release_cache()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "comfyui-console-backend/tags" in url:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"name": "9.9.1", "last_updated": "2026-12-01T10:00:00Z", "digest": "sha256:be5"},
                        {"name": "9.9.0", "last_updated": "2026-12-01T09:00:00Z", "digest": "sha256:be41"},
                        {"name": "0.4.0", "last_updated": "2026-12-01T08:00:00Z", "digest": "sha256:be40"},
                        {"name": "latest", "last_updated": "2026-12-01T10:00:00Z"},
                    ]
                },
            )
        if "comfyui-console-frontend/tags" in url:
            # 9.9.1 仅在后端存在、前端缺失时应自动过滤掉，确保双镜像一致
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"name": "9.9.0", "last_updated": "2026-12-01T09:00:00Z", "digest": "sha256:fe41"},
                        {"name": "0.4.0", "last_updated": "2026-12-01T08:00:00Z", "digest": "sha256:fe40"},
                        {"name": "latest", "last_updated": "2026-12-01T09:00:00Z"},
                    ]
                },
            )
        if "api.github.com" in url:
            raise httpx.ConnectError("github unreachable", request=request)
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    with SessionLocal() as db:
        data = upgrade_service.check_releases(db, force_refresh=True, http_client=mock_client)

    assert data["github_reachable"] is False
    assert data["hub_error"] is None
    assert data["latest_version"] == "9.9.0"
    assert data["has_update"] is True
    assert [r["version"] for r in data["releases"]] == ["9.9.0", "0.4.0"]
    assert data["has_latest_tag"] is True


def test_preflight_blocks_busy_and_allows_force_with_backup(monkeypatch, tmp_path) -> None:
    admin_hdr = _login("admin", "admin123")
    with SessionLocal() as db:
        admin = db.query(User).filter(User.username == "admin").first()
        assert admin is not None
        gt = db.query(GenerationType).first()
        assert gt is not None
        batch = Batch(user_id=admin.id, name="upgrade-preflight-batch", generation_type_id=gt.id)
        proj = ShortDramaProject(owner_id=admin.id, name="upgrade-preflight-proj")
        db.add_all([batch, proj])
        db.flush()
        busy_task = Task(
            batch_id=batch.id,
            user_id=admin.id,
            generation_type_id=gt.id,
            status="RUNNING",
            params={},
        )
        board = FreeCanvasBoard(project_id=proj.id, title="upgrade-preflight-board")
        db.add_all([busy_task, board])
        db.flush()
        tl = FreeCanvasTimeline(board_id=board.id)
        db.add(tl)
        db.flush()
        render = FreeCanvasTimelineRender(
            board_id=board.id,
            timeline_id=tl.id,
            user_id=admin.id,
            status="running",
            snapshot_json={},
        )
        db.add(render)
        db.commit()
        busy_ids = (busy_task.id, render.id, tl.id, board.id, batch.id, proj.id)

    called_jobs: list[dict[str, Any]] = []
    fake_backup = tmp_path / "dummy.sql"
    fake_backup.write_text("-- backup", encoding="utf-8")

    monkeypatch.setattr(settings, "updater_url", "http://updater.mock:9100")
    monkeypatch.setattr(settings, "updater_token", "tok123")
    monkeypatch.setattr(
        upgrade_service,
        "probe_updater",
        lambda http_client=None: (True, {"phase": "idle", "in_progress": False}),
    )
    monkeypatch.setattr(
        upgrade_service.database_service,
        "export_database",
        lambda db: (fake_backup, fake_backup.stat().st_size, False),
    )

    class FakeResp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"phase": "starting", "in_progress": True}

    class FakeHttpClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            called_jobs.append({"url": url, "headers": headers, "json": json})
            return FakeResp()

        def close(self):
            pass

    monkeypatch.setattr(upgrade_service.httpx, "Client", FakeHttpClient)

    try:
        # 1. 有在途任务且未勾选强制 -> 409 拦截
        pre = client.get("/api/v2/system/upgrade/preflight", headers=admin_hdr)
        assert pre.status_code == 200
        assert pre.json()["busy_tasks"] >= 1
        assert pre.json()["busy_renders"] >= 1

        blocked = client.post(
            "/api/v2/system/upgrade/start",
            json={"target_version": "0.4.1", "force_when_busy": False},
            headers=admin_hdr,
        )
        assert blocked.status_code == 409
        assert not called_jobs

        # 2. 保存 mirror 配置 & 强制升级 -> 自动备份并下发带 mirror 前缀的目标镜像给 updater
        cfg = client.patch(
            "/api/v2/system/upgrade/config",
            json={"registry_mirror": "https://docker.1ms.run/"},
            headers=admin_hdr,
        )
        assert cfg.status_code == 200
        assert cfg.json()["registry_mirror"] == "docker.1ms.run"

        ok = client.post(
            "/api/v2/system/upgrade/start",
            json={"target_version": "0.4.1", "force_when_busy": True},
            headers=admin_hdr,
        )
        assert ok.status_code == 200, ok.text
        assert len(called_jobs) == 1
        job = called_jobs[0]["json"]
        assert job["target_backend_image"] == "docker.1ms.run/cloners/comfyui-console-backend:0.4.1"
        assert job["target_frontend_image"] == "docker.1ms.run/cloners/comfyui-console-frontend:0.4.1"
        assert job["backup_file"].startswith("pre_upgrade_")
        assert called_jobs[0]["headers"]["X-Updater-Token"] == "tok123"
    finally:
        with SessionLocal() as db:
            db.query(FreeCanvasTimelineRender).filter(FreeCanvasTimelineRender.id == busy_ids[1]).delete()
            db.query(FreeCanvasTimeline).filter(FreeCanvasTimeline.id == busy_ids[2]).delete()
            db.query(FreeCanvasBoard).filter(FreeCanvasBoard.id == busy_ids[3]).delete()
            db.query(ShortDramaProject).filter(ShortDramaProject.id == busy_ids[5]).delete()
            db.query(Task).filter(Task.id == busy_ids[0]).delete()
            db.query(Batch).filter(Batch.id == busy_ids[4]).delete()
            db.commit()


def test_updater_docker_recreate_migration_and_auto_rollback(monkeypatch, tmp_path) -> None:
    mod = _load_updater_module()
    monkeypatch.setattr(mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(mod, "STATE_FILE", tmp_path / "upgrade" / "state.json")
    monkeypatch.setattr(mod, "UPDATER_TOKEN", "secret-tok")

    docker_calls: list[tuple[str, str]] = []
    pulled: list[str] = []

    backend_inspect = {
        "Id": "be-old-1",
        "Name": "/comfyui-console-backend-1",
        "Config": {
            "Image": "cloners/comfyui-console-backend:0.4.0",
            "Env": ["COMFY_CONSOLE_DATABASE_URL=postgresql://db/app"],
            "WorkingDir": "/app",
            "Labels": {"com.docker.compose.project": "comfyui-console", "com.docker.compose.service": "backend"},
        },
        "HostConfig": {
            "Binds": ["/host/data:/app/data:rw"],
            "PortBindings": {"8000/tcp": [{"HostPort": "8000"}]},
            "RestartPolicy": {"Name": "unless-stopped"},
            "NetworkMode": "comfyui-console_default",
        },
        "NetworkSettings": {"Networks": {"comfyui-console_default": {"Aliases": ["backend", "be-old-1"]}}},
    }
    frontend_inspect = {
        "Id": "fe-old-1",
        "Name": "/comfyui-console-frontend-1",
        "Config": {
            "Image": "cloners/comfyui-console-frontend:0.4.0",
            "Env": [],
            "Labels": {"com.docker.compose.project": "comfyui-console", "com.docker.compose.service": "frontend"},
        },
        "HostConfig": {"NetworkMode": "comfyui-console_default", "RestartPolicy": {"Name": "unless-stopped"}},
        "NetworkSettings": {"Networks": {"comfyui-console_default": {"Aliases": ["frontend", "fe-old-1"]}}},
    }

    recreate_payload = mod.build_recreate_payload(backend_inspect, "cloners/comfyui-console-backend:0.5.0")
    assert recreate_payload["Image"] == "cloners/comfyui-console-backend:0.5.0"
    assert recreate_payload["HostConfig"]["Binds"] == ["/host/data:/app/data:rw"]
    assert "backend" in recreate_payload["NetworkingConfig"]["EndpointsConfig"]["comfyui-console_default"]["Aliases"]
    assert "be-old-1" not in recreate_payload["NetworkingConfig"]["EndpointsConfig"]["comfyui-console_default"]["Aliases"]

    class MockDocker:
        def list_containers(self):
            return [
                {"Id": "be-old-1", "Names": ["/comfyui-console-backend-1"], "State": "running", "Labels": backend_inspect["Config"]["Labels"]},
                {"Id": "fe-old-1", "Names": ["/comfyui-console-frontend-1"], "State": "running", "Labels": frontend_inspect["Config"]["Labels"]},
            ]

        def inspect_container(self, cid):
            return backend_inspect if "be" in cid else frontend_inspect

        def pull_image(self, image):
            pulled.append(image)

        def create_container(self, body, name=None):
            docker_calls.append(("create", f"{name}:{body['Image']}"))
            return f"new-{name}"

        def start_container(self, cid):
            docker_calls.append(("start", cid))

        def stop_container(self, cid, wait_seconds=15):
            docker_calls.append(("stop", cid))

        def rename_container(self, cid, new_name):
            docker_calls.append(("rename", f"{cid}->{new_name}"))

        def remove_container(self, cid, force=False):
            docker_calls.append(("remove", cid))

        def wait_container(self, cid, timeout=300.0):
            docker_calls.append(("wait", cid))
            return 0

        def container_logs(self, cid):
            return ""

    # 1) 成功路径
    if mod._lock.acquire(blocking=False):
        mod.execute_upgrade_job(
            target_version="0.5.0",
            target_backend_image="cloners/comfyui-console-backend:0.5.0",
            target_frontend_image="cloners/comfyui-console-frontend:0.5.0",
            current_version="0.4.0",
            backup_file="pre_upgrade.sql",
            docker=MockDocker(),
            health_checker=lambda expected_version=None: (True, "0.5.0"),
        )
    st = mod.read_state()
    assert st["phase"] == "succeeded"
    assert st["previous_backend_image"] == "cloners/comfyui-console-backend:0.4.0"
    assert any(c[0] == "create" and c[1].startswith("comfyui-upgrade-migrate-") for c in docker_calls)

    # 2) 健康校验失败 -> 自动回退上一镜像
    docker_calls.clear()
    if mod._lock.acquire(blocking=False):
        mod.execute_upgrade_job(
            target_version="0.5.0",
            target_backend_image="cloners/comfyui-console-backend:0.5.0",
            target_frontend_image="cloners/comfyui-console-frontend:0.5.0",
            current_version="0.4.0",
            docker=MockDocker(),
            health_checker=lambda expected_version=None: (False, "500 error"),
        )
    st2 = mod.read_state()
    assert st2["phase"] == "rolled_back"
    assert any(c == ("create", "comfyui-console-backend-1:cloners/comfyui-console-backend:0.4.0") for c in docker_calls)

    # 3) Updater FastAPI Token 鉴权
    up_client = TestClient(mod.app)
    assert up_client.get("/status").status_code == 401
    assert up_client.get("/status", headers={"X-Updater-Token": "secret-tok"}).status_code == 200
