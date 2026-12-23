"""P0 性能优化回归测试：HTTP Range 206 流式播放、媒体 query token 鉴权、WS 心跳、升级检查负缓存。"""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.config import settings
from app.core.security import create_access_token
from app.db import SessionLocal
from app.main import app
from app.models import Resource, User
from app.services import share_service, upgrade_service
from app.storage.local_fs import get_storage


def _seed_video_resource() -> tuple[int, str, str]:
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        assert admin is not None
        token = create_access_token(admin.username)
        key = "resources/test-range-stream.mp4"
        get_storage().save_bytes(b"0123456789abcdef", key)
        r = Resource(
            owner_id=admin.id,
            media_type="video",
            direction="output",
            filename="stream.mp4",
            mime="video/mp4",
            size=16,
            sha256="a" * 64,
            storage_key=key,
            visibility="private",
        )
        db.add(r)
        db.commit()
        db.refresh(r)
        return r.id, token, key
    finally:
        db.close()


def test_resource_file_supports_query_token_and_range_206() -> None:
    rid, token, key = _seed_video_resource()
    try:
        client = TestClient(app)
        # 1. 无 Range：200 且声明 Accept-Ranges: bytes
        full = client.get(f"/api/v1/resources/{rid}/file?token={token}")
        assert full.status_code == 200
        assert full.content == b"0123456789abcdef"
        assert full.headers.get("accept-ranges") == "bytes"
        assert full.headers.get("referrer-policy") == "no-referrer"

        # 2. 区间 Range：206 Partial Content
        part = client.get(f"/api/v1/resources/{rid}/file?token={token}", headers={"Range": "bytes=2-5"})
        assert part.status_code == 206
        assert part.content == b"2345"
        assert part.headers.get("content-range") == "bytes 2-5/16"
        assert part.headers.get("content-length") == "4"

        # 3. 后缀 Range：最后 4 字节
        tail = client.get(f"/api/v1/resources/{rid}/file?token={token}", headers={"Range": "bytes=-4"})
        assert tail.status_code == 206
        assert tail.content == b"cdef"
        assert tail.headers.get("content-range") == "bytes 12-15/16"

        # 4. 越界 Range：416
        oob = client.get(f"/api/v1/resources/{rid}/file?token={token}", headers={"Range": "bytes=100-200"})
        assert oob.status_code == 416
        assert oob.headers.get("content-range") == "bytes */16"

        # 5. 无效 token：401
        bad = client.get(f"/api/v1/resources/{rid}/file?token=bad-token")
        assert bad.status_code == 401
    finally:
        get_storage().delete(key)


def test_share_download_supports_range_206() -> None:
    rid, _, key = _seed_video_resource()
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        assert admin is not None
        share = share_service.create_share(db, rid, None, None, True, admin.id)
        share_token = share.token
    finally:
        db.close()

    try:
        client = TestClient(app)
        part = client.get(f"/s/{share_token}/file", headers={"Range": "bytes=4-7"})
        assert part.status_code == 206
        assert part.content == b"4567"
        assert part.headers.get("content-range") == "bytes 4-7/16"
    finally:
        get_storage().delete(key)


def test_ws_ping_pong_heartbeat() -> None:
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        assert admin is not None
        token = create_access_token(admin.username)
    finally:
        db.close()

    client = TestClient(app)
    with client.websocket_connect(f"/ws/events?token={token}") as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_upgrade_check_caches_hub_errors(monkeypatch) -> None:
    calls = 0

    def _boom(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise RuntimeError("offline")

    upgrade_service._release_cache.update({"key": None, "expires_at": 0.0, "data": None})
    monkeypatch.setattr(upgrade_service, "_fetch_docker_hub_tags", _boom)
    monkeypatch.setattr(upgrade_service, "_fetch_github_releases", lambda *_a, **_k: (False, {}))

    db = SessionLocal()
    try:
        first = upgrade_service.check_releases(db)
        assert first["hub_error"]
        count_after_first = calls
        second = upgrade_service.check_releases(db)
        assert second["hub_error"] == first["hub_error"]
        assert calls == count_after_first
    finally:
        upgrade_service._release_cache.update({"key": None, "expires_at": 0.0, "data": None})
        db.close()


def test_batch_statuses_bulk_summary_and_dashboard_and_menu() -> None:
    from app.models import Batch, Task
    from app.services import dashboard_service, generation_type_service

    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        assert admin is not None
        token = create_access_token(admin.username)
        b1 = Batch(user_id=admin.id, name="perf-b1", source="manual")
        b2 = Batch(user_id=admin.id, name="perf-b2", source="manual")
        db.add_all([b1, b2])
        db.flush()
        db.add_all([
            Task(batch_id=b1.id, row_no=0, user_id=admin.id, params={"prompt": "a"}, status="SUCCESS"),
            Task(batch_id=b1.id, row_no=1, user_id=admin.id, params={"prompt": "b"}, status="FAILED"),
            Task(batch_id=b2.id, row_no=0, user_id=admin.id, params={"prompt": "c"}, status="SUCCESS"),
        ])
        db.commit()
        b1_id, b2_id = b1.id, b2.id

        # 验证批量预加载版 menu_tree 与 SQL 聚合版 dashboard_service
        menu = generation_type_service.menu_tree(db)
        assert isinstance(menu, dict) and len(menu) > 0
        summary = dashboard_service.get_summary(db)
        assert summary["tasks"]["total"] >= 3
        assert len(summary["trend"]) == 7
    finally:
        db.close()

    client = TestClient(app)
    resp = client.get(
        f"/api/v1/batches/statuses?ids={b1_id},{b2_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data[str(b1_id)] == {"state": "PARTIAL", "total": 2, "success": 1, "failed": 1, "cancelled": 0}
    assert data[str(b2_id)] == {"state": "SUCCESS", "total": 1, "success": 1, "failed": 0, "cancelled": 0}


def test_x_accel_redirect_headers_and_encoding(monkeypatch) -> None:
    db = SessionLocal()
    key = "resources/2026-12/中文 文件#1.mp4"
    try:
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        assert admin is not None
        token = create_access_token(admin.username)
        get_storage().save_bytes(b"0123456789abcdef", key)
        r = Resource(
            owner_id=admin.id,
            media_type="video",
            direction="output",
            filename="中文 文件#1.mp4",
            mime="video/mp4",
            size=16,
            sha256="b" * 64,
            storage_key=key,
            visibility="private",
        )
        db.add(r)
        db.commit()
        db.refresh(r)
        rid = r.id
        share = share_service.create_share(db, rid, None, None, True, admin.id)
        share_token = share.token
    finally:
        db.close()

    monkeypatch.setattr(settings, "accel_redirect_prefix", "/internal-media")
    try:
        client = TestClient(app)
        resp = client.get(f"/api/v1/resources/{rid}/file?token={token}")
        assert resp.status_code == 200
        assert resp.content == b""
        accel = resp.headers.get("x-accel-redirect") or ""
        assert accel.startswith("/internal-media/resources/2026-12/")
        assert "%20" in accel and "%23" in accel
        assert resp.headers.get("content-type") == "video/mp4"
        assert resp.headers.get("referrer-policy") == "no-referrer"

        share_resp = client.get(f"/s/{share_token}/file")
        assert share_resp.status_code == 200
        assert share_resp.content == b""
        assert share_resp.headers.get("x-accel-redirect") == accel
    finally:
        get_storage().delete(key)


def test_free_canvas_lightweight_viewport_update(monkeypatch) -> None:
    monkeypatch.setattr(settings, "v5_canvas_enabled", True)
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        assert admin is not None
        token = create_access_token(admin.username)
    finally:
        db.close()

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    proj = client.get("/api/v2/free-canvas/ensure-project", headers=headers)
    assert proj.status_code == 200
    project_id = proj.json()["id"]

    created = client.post(
        f"/api/v2/free-canvas/projects/{project_id}/boards",
        json={"title": "视口性能测试"},
        headers=headers,
    )
    assert created.status_code == 201
    board = created.json()
    board_id = board["id"]
    orig_version = board["lock_version"]

    vp_resp = client.patch(
        f"/api/v2/free-canvas/boards/{board_id}/viewport",
        json={"viewport": {"x": 120.5, "y": -45.0, "zoom": 1.25}},
        headers=headers,
    )
    assert vp_resp.status_code == 200
    vp_data = vp_resp.json()
    assert vp_data["id"] == board_id
    assert vp_data["lock_version"] == orig_version
    assert "nodes" not in vp_data and "edges" not in vp_data
    assert vp_data["viewport"] == {"x": 120.5, "y": -45.0, "zoom": 1.25}

    fetched = client.get(f"/api/v2/free-canvas/boards/{board_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["viewport"] == {"x": 120.5, "y": -45.0, "zoom": 1.25}
    assert fetched.json()["lock_version"] == orig_version


def test_resource_folders_tree_read_is_idempotent() -> None:
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        assert admin is not None
        token = create_access_token(admin.username)
    finally:
        db.close()

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    first = client.get("/api/v1/resource-folders/tree", headers=headers)
    assert first.status_code == 200
    second = client.get("/api/v1/resource-folders/tree", headers=headers)
    assert second.status_code == 200
    assert len(second.json()) == len(first.json())


def test_list_resources_returns_x_total_count_and_paginates() -> None:
    db = SessionLocal()
    created_ids: list[int] = []
    try:
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        assert admin is not None
        token = create_access_token(admin.username)
        tag = f"pgtest_{uuid.uuid4().hex[:8]}"
        for idx in range(5):
            r = Resource(
                owner_id=admin.id,
                media_type="image",
                direction="input",
                filename=f"{tag}_{idx}.png",
                mime="image/png",
                size=16,
                sha256=f"{idx:064x}",
                storage_key=f"tests/{tag}_{idx}.png",
                visibility="private",
            )
            db.add(r)
            db.flush()
            created_ids.append(r.id)
        db.commit()
    finally:
        db.close()

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        p1 = client.get(f"/api/v1/resources?keyword={tag}&limit=2&offset=0", headers=headers)
        assert p1.status_code == 200
        assert p1.headers.get("X-Total-Count") == "5"
        assert len(p1.json()) == 2

        p2 = client.get(f"/api/v1/resources?keyword={tag}&limit=2&offset=2", headers=headers)
        assert p2.status_code == 200
        assert p2.headers.get("X-Total-Count") == "5"
        assert len(p2.json()) == 2

        p3 = client.get(f"/api/v1/resources?keyword={tag}&limit=2&offset=4", headers=headers)
        assert p3.status_code == 200
        assert p3.headers.get("X-Total-Count") == "5"
        assert len(p3.json()) == 1

        all_ids = [item["id"] for resp in (p1, p2, p3) for item in resp.json()]
        assert all_ids == list(reversed(created_ids))

        # 超出范围的页码返回空列表但 X-Total-Count 仍准确
        p4 = client.get(f"/api/v1/resources?keyword={tag}&limit=2&offset=10", headers=headers)
        assert p4.status_code == 200
        assert p4.headers.get("X-Total-Count") == "5"
        assert p4.json() == []
    finally:
        db = SessionLocal()
        try:
            db.query(Resource).filter(Resource.id.in_(created_ids)).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()
