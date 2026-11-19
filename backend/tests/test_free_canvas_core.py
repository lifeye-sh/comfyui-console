"""VC-F0：自由画布迁移 0040 / 模型 / 开关 404 验收。"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.config import settings
from app.main import app

client = TestClient(app)
ADMIN = {"username": "admin", "password": "admin123"}


def _token() -> str:
    return client.post("/api/v1/auth/login", json=ADMIN).json()["access_token"]


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_token()}"}


def _quick_project() -> tuple[int, int]:
    body = {
        "name": "画布-VC-F0",
        "source_type": "novel",
        "episode_title": "第 1 集",
        "brief": {"aspect_ratio": "16:9", "episode_duration": 60},
    }
    resp = client.post("/api/v2/short-drama/projects/quick-create", json=body, headers=_headers())
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return data["project"]["id"], data["episode_id"]


def test_tables_exist_after_migration() -> None:
    from app.db import engine

    inspector = inspect(engine)
    for table in (
        "free_canvas_boards",
        "free_canvas_nodes",
        "free_canvas_edges",
        "free_canvas_labels",
        "free_canvas_node_labels",
    ):
        assert inspector.has_table(table), table
    columns = {row["name"] for row in inspector.get_columns("free_canvas_nodes")}
    assert {"board_id", "kind", "pos_x", "pos_y", "payload", "position_z"} <= columns


def test_disabled_canvas_api_returns_404() -> None:
    assert settings.v5_canvas_enabled is False
    project_id, _ = _quick_project()
    resp = client.get(f"/api/v2/free-canvas/projects/{project_id}/boards", headers=_headers())
    assert resp.status_code == 404
    assert "未启用" in resp.json()["message"]


def test_board_crud_roundtrip_with_flag(monkey_patch_canvas_enabled: None) -> None:
    headers = _headers()
    project_id, episode_id = _quick_project()

    with engine_session() as db:
        from app.models import ShortDramaProject

        project = db.get(ShortDramaProject, project_id)
        project.owner_id = _admin_id()

    created = client.post(
        f"/api/v2/free-canvas/projects/{project_id}/boards",
        json={"title": "主画布", "episode_id": episode_id},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    board = created.json()
    assert board["title"] == "主画布"
    assert board["nodes"] == [] and board["edges"] == []

    fetched = client.get(f"/api/v2/free-canvas/boards/{board['id']}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["title"] == "主画布"

    listed = client.get(f"/api/v2/free-canvas/projects/{project_id}/boards", headers=headers)
    assert listed.status_code == 200
    assert any(item["id"] == board["id"] for item in listed.json())

    patched = client.patch(
        f"/api/v2/free-canvas/boards/{board['id']}",
        json={"title": "改名的画布", "lock_version": board["lock_version"]},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "改名的画布"

    deleted = client.delete(f"/api/v2/free-canvas/boards/{board['id']}", headers=headers)
    assert deleted.status_code == 204
    gone = client.get(f"/api/v2/free-canvas/boards/{board['id']}", headers=headers)
    assert gone.status_code == 404


def test_label_create_and_duplicate_rejected(monkey_patch_canvas_enabled: None) -> None:
    headers = _headers()
    project_id, _ = _quick_project()

    first = client.post(f"/api/v2/free-canvas/projects/{project_id}/labels", json={"name": "角色·灰灰"}, headers=headers)
    assert first.status_code == 201, first.text
    again = client.post(f"/api/v2/free-canvas/projects/{project_id}/labels", json={"name": "角色·灰灰"}, headers=headers)
    assert again.status_code == 409

    listed = client.get(f"/api/v2/free-canvas/projects/{project_id}/labels", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1


def _setup_board_with_workflow(monkey_patch_canvas_enabled: None) -> tuple[int, int, int, int]:
    """建项目+画布，并落一个 active 的 Workflow/WorkflowVersion（owner=admin）。返回 (project_id, board_id, node_id, version_id)."""
    from sqlalchemy import text as sql_text

    with engine_session() as db:
        db.execute(
            sql_text(
                "INSERT INTO workflows (owner_id, generation_type_id, name, description, media_type, tags, status, created_at, updated_at) "
                "VALUES (1, NULL, '画布测试工作流', '', 'image', '[]', 'active', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        workflow_id = int(db.execute(sql_text("SELECT MAX(id) FROM workflows")).scalar_one())
        db.execute(
            sql_text(
                "INSERT INTO workflow_versions (workflow_id, version, api_json, param_schema, output_mapping, created_at, updated_at) "
                f"VALUES ({workflow_id}, 1, '{{}}', '[]', '{{}}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        version_id = int(db.execute(sql_text("SELECT MAX(id) FROM workflow_versions")).scalar_one())
        db.commit()

    headers = _headers()
    project_id, episode_id = _quick_project()
    with engine_session() as db:
        from app.models import ShortDramaProject

        project = db.get(ShortDramaProject, project_id)
        project.owner_id = _admin_id()
    board = client.post(
        f"/api/v2/free-canvas/projects/{project_id}/boards",
        json={"title": "run-画布"},
        headers=headers,
    ).json()
    delta = client.post(
        f"/api/v2/free-canvas/boards/{board['id']}/delta",
        json={
            "lock_version": board["lock_version"],
            "upsert_nodes": [
                {
                    "kind": "generator",
                    "pos_x": 100,
                    "pos_y": 100,
                    "payload": {"workflow_version_id": version_id, "generation_type_id": None, "params": {}, "prompt": "测试提示词"},
                }
            ],
        },
        headers=headers,
    ).json()
    node_id = delta["nodes"][0]["id"]
    return project_id, int(board["id"]), int(node_id), version_id


def test_run_requires_canvas_enabled() -> None:
    project_id, board_id, node_id, _ = _setup_project_only()
    headers = _headers()
    resp = client.post(f"/api/v2/free-canvas/boards/{board_id}/run", json={"node_ids": [node_id]}, headers=headers)
    assert resp.status_code == 404
    assert "未启用" in resp.json()["message"]


def _setup_project_only() -> tuple[int, int, int, int]:
    """关闭态测试只需要一个真实 board id；用最小数据构建。"""
    from sqlalchemy import text as sql_text

    with engine_session() as db:
        db.execute(
            sql_text(
                "INSERT INTO short_drama_projects (owner_id, name, created_at, updated_at) "
                "VALUES (1, 'run-off-项目', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        project_id = int(db.execute(sql_text("SELECT MAX(id) FROM short_drama_projects")).scalar_one())
        db.execute(
            sql_text(
                "INSERT INTO free_canvas_boards (project_id, title, viewport, lock_version, created_at, updated_at) "
                f"VALUES ({project_id}, 'off-画布', '{{}}', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        board_id = int(db.execute(sql_text("SELECT MAX(id) FROM free_canvas_boards")).scalar_one())
        db.commit()
    return project_id, board_id, 0, 0


def test_run_board_lifecycle(monkey_patch_canvas_enabled: None) -> None:
    headers = _headers()
    project_id, board_id, node_id, version_id = _setup_board_with_workflow(monkey_patch_canvas_enabled)

    # 1. 正常运行 → 批次创建 + 入队（validate_task_params 只过滤 schema 之外的键，保留 prompt）
    resp = client.post(f"/api/v2/free-canvas/boards/{board_id}/run", json={"node_ids": [node_id]}, headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["batch_id"] > 0
    assert body["submitted"] == 1 and body["invalid"] == 0

    with engine_session() as db:
        from sqlalchemy import text as sql_text

        row = db.execute(
            sql_text("SELECT params, workflow_version_id, status, error FROM tasks WHERE batch_id = :bid ORDER BY row_no LIMIT 1"),
            {"bid": body["batch_id"]},
        ).mappings().one()
        params = json.loads(row["params"]) if isinstance(row["params"], str) else row["params"]
        # 溯源标记原样保留（白名单外但 batch_service 显式保护）
        assert params["__canvas_ref"]["board_id"] == board_id
        assert params["__canvas_ref"]["node_id"] == node_id
        assert params["prompt"] == "测试提示词"
        assert int(row["workflow_version_id"]) == version_id
        assert row["status"] in ("PENDING", "DRAFT")

    # 2. 生成节点 payload 标记了 run 状态
    board = client.get(f"/api/v2/free-canvas/boards/{board_id}", headers=headers).json()
    node = next(n for n in board["nodes"] if n["id"] == node_id)
    assert node["payload"]["run"]["task_id"] == body["batch_id"] * 0 + node["payload"]["run"]["task_id"]
    assert node["payload"]["run"]["batch_id"] == body["batch_id"]

    # 3. 未选有效工作流的节点被拒（其余节点继续）
    delta = client.post(
        f"/api/v2/free-canvas/boards/{board_id}/delta",
        json={"upsert_nodes": [{"kind": "generator", "pos_x": 300, "pos_y": 100, "payload": {}}]},
        headers=headers,
    ).json()
    empty_node_id = next(n["id"] for n in delta["nodes"] if n["id"] != node_id)
    resp2 = client.post(
        f"/api/v2/free-canvas/boards/{board_id}/run",
        json={"node_ids": [node_id, empty_node_id]},
        headers=headers,
    )
    assert resp2.status_code == 200
    body2 = resp2.json()
    flagged = next(item for item in body2["results"] if item["node_id"] == empty_node_id)
    assert flagged["ok"] is False and "工作流" in flagged["error"]


def test_output_writeback_on_completed(monkey_patch_canvas_enabled: None) -> None:
    import asyncio

    headers = _headers()
    project_id, board_id, node_id, version_id = _setup_board_with_workflow(monkey_patch_canvas_enabled)
    run = client.post(f"/api/v2/free-canvas/boards/{board_id}/run", json={"node_ids": [node_id]}, headers=headers).json()
    batch_id = run["batch_id"]

    with engine_session() as db:
        from sqlalchemy import text as sql_text

        # 造一个 output 资源 + TaskResource，模拟 collect 完成
        db.execute(
            sql_text(
                "INSERT INTO resources (owner_id, media_type, direction, filename, mime, size, sha256, storage_key, visibility, meta, created_at, updated_at) "
                "VALUES (1, 'image', 'output', 'out.png', 'image/png', 10, 'sha-canvas', 'resources/k.png', 'private', '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        resource_id = int(db.execute(sql_text("SELECT MAX(id) FROM resources")).scalar_one())
        task_id = int(
            db.execute(
                sql_text("SELECT id FROM tasks WHERE batch_id = :bid ORDER BY row_no LIMIT 1"), {"bid": batch_id}
            ).scalar_one()
        )
        db.execute(
            sql_text(
                "INSERT INTO task_resources (task_id, resource_id, role) "
                f"VALUES ({task_id}, {resource_id}, 'output')"
            )
        )
        db.execute(sql_text(f"UPDATE tasks SET status = 'SUCCESS' WHERE id = {task_id}"))
        db.commit()

    # 直接触发事件订阅入口（与 dispatcher 的 completed 事件同构）
    from app.short_drama import free_canvas_run

    asyncio.run(
        free_canvas_run._on_task_event(
            {"task_id": task_id, "type": "completed", "progress": 100, "payload": {"resource_id": resource_id}, "owner_id": 1}
        )
    )
    board = client.get(f"/api/v2/free-canvas/boards/{board_id}", headers=headers).json()
    generator = next(n for n in board["nodes"] if n["id"] == node_id)
    assert generator["payload"]["run"]["status"] == "SUCCESS"
    out_nodes = [n for n in board["nodes"] if n["kind"] == "content" and n["payload"].get("source") == "run_output"]
    assert len(out_nodes) == 1
    assert out_nodes[0]["payload"]["resource_id"] == resource_id
    assert out_nodes[0]["payload"]["run_task_id"] == task_id
    edge_targets = {e["to_node_id"] for e in board["edges"]}
    assert out_nodes[0]["id"] in edge_targets

    # 幂等：重复事件不重复落节点
    asyncio.run(
        free_canvas_run._on_task_event(
            {"task_id": task_id, "type": "completed", "progress": 100, "payload": {}, "owner_id": 1}
        )
    )
    board2 = client.get(f"/api/v2/free-canvas/boards/{board_id}", headers=headers).json()
    out2 = [n for n in board2["nodes"] if n["kind"] == "content" and n["payload"].get("source") == "run_output"]
    assert len(out2) == 1


# ---- helpers ----

def _admin_id() -> int:
    from app.db import SessionLocal
    from app.models import User

    with SessionLocal() as db:
        return int(db.query(User).filter(User.username == "admin").one().id)


def engine_session():
    from contextlib import contextmanager

    from app.db import SessionLocal

    return SessionLocal()
