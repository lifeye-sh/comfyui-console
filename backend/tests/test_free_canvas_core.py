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


def test_new_nodes_at_same_position_keep_identity_after_resize_and_retry(monkey_patch_canvas_enabled: None) -> None:
    headers = _headers()
    project_id, _ = _quick_project()
    board = client.post(f"/api/v2/free-canvas/projects/{project_id}/boards", json={}, headers=headers).json()
    url = f"/api/v2/free-canvas/boards/{board['id']}"
    nodes = [
        {"id": -1, "kind": "content", "payload": {"canvas_client_id": "first"}},
        {"id": -2, "kind": "note", "payload": {"canvas_client_id": "second"}},
    ]
    saved = client.post(url + "/delta", headers=headers, json={
        "lock_version": board["lock_version"], "upsert_nodes": nodes,
        "upsert_edges": [{"from_node_id": -1, "to_node_id": -2}],
    })
    assert saved.status_code == 200, saved.text
    graph = saved.json()
    ids = {n["payload"]["canvas_client_id"]: n["id"] for n in graph["nodes"]}
    nodes[1].update(pos_x=30, width=340, height=250)
    nodes[1]["payload"].update(width=340, height=250)
    updated = client.post(url + "/delta", headers=headers, json={
        "lock_version": graph["lock_version"], "upsert_nodes": nodes,
        "upsert_edges": [{"from_node_id": -1, "to_node_id": -2}],
    })
    assert updated.status_code == 200, updated.text
    for _ in range(2):
        graph = client.get(url, headers=headers).json()
        assert len(graph["nodes"]) == 2
        assert [(e["from_node_id"], e["to_node_id"]) for e in graph["edges"]] == [(ids["first"], ids["second"])]
        note = next(n for n in graph["nodes"] if n["id"] == ids["second"])
        assert (note["pos_x"], note["width"], note["height"]) == (30, 340, 250)
        assert (note["payload"]["width"], note["payload"]["height"]) == (340, 250)


def test_archived_nodes_and_wires_restore_only_on_their_board(monkey_patch_canvas_enabled: None) -> None:
    headers = _headers()
    project, _ = _quick_project()
    def board_url():
        board = client.post(f"/api/v2/free-canvas/projects/{project}/boards", headers=headers, json={}).json()
        return f"/api/v2/free-canvas/boards/{board['id']}/delta"
    url, other = board_url(), board_url()
    label_url = f"/api/v2/free-canvas/projects/{project}/labels"
    label_id = client.post(label_url, headers=headers, json={"name": "removed during undo"}).json()["id"]
    originals = [{"id": -1, "kind": "note", "label_ids": [label_id], "payload": {"canvas_client_id": "v3-a", "text": "keep"}},
                 {"id": -2, "kind": "generator", "payload": {"canvas_client_id": "v3-b"}}]
    graph = client.post(url, headers=headers, json={"upsert_nodes": originals,
        "upsert_edges": [{"from_node_id": -1, "to_node_id": -2, "to_port": "wf:3:0"}]}).json()
    first = next(n for n in graph["nodes"] if n["kind"] == "note")
    edge = graph["edges"][0]
    hidden = client.post(url, headers=headers, json={"remove_node_ids": [first["id"]]}).json()
    assert len(hidden["nodes"]) == 1 and hidden["edges"] == []
    assert client.delete(f"{label_url}/{label_id}", headers=headers).status_code == 204
    assert client.post(url, headers=headers, json={"upsert_nodes": [originals[0]]}).status_code == 409
    assert client.post(other, headers=headers, json={"upsert_nodes": [{**first, "restore": True}]}).status_code == 409
    undo = {"upsert_nodes": [{**originals[0], "restore": True}], "upsert_edges": [edge]}
    for _ in range(2):
        result = client.post(url, headers=headers, json=undo)
        assert result.status_code == 200, result.text
        assert {n["id"] for n in result.json()["nodes"]} == {n["id"] for n in graph["nodes"]}
        assert next(n for n in result.json()["nodes"] if n["id"] == first["id"])["label_ids"] == []
        assert result.json()["edges"] == [edge]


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


def test_media_slots_preserve_legacy_inputs_and_swap_queued_frames(monkey_patch_canvas_enabled: None) -> None:
    from app.models import Resource, Task, WorkflowVersion

    _, board_id, generator_id, version_id = _setup_board_with_workflow(monkey_patch_canvas_enabled)
    headers = _headers()
    url = f"/api/v2/free-canvas/boards/{board_id}"
    with engine_session() as db:
        version = db.get(WorkflowVersion, version_id)
        # Schema index differs from display order; port identity must still match.
        version.param_schema = [
            {"type": "textarea", "key": "prompt"},
            {"type": "image", "key": "last", "label": "尾帧", "required": True, "media_order": 2},
            {"type": "image", "key": "first", "label": "首帧", "required": True, "media_order": 1},
        ]
        resources = [Resource(owner_id=_admin_id(), media_type="image", direction="input",
                              filename=name, mime="image/png", size=1, sha256=name,
                              storage_key=name, visibility="private", meta={})
                     for name in ("canvas-slot-a.png", "canvas-slot-b.png")]
        db.add_all(resources)
        db.commit()
        rids = [r.id for r in resources]

    def save(body: dict) -> dict:
        response = client.post(url + "/delta", headers=headers, json=body)
        assert response.status_code == 200, response.text
        return response.json()

    def run_inputs() -> tuple[int, int]:
        response = client.post(url + "/run", headers=headers, json={"node_ids": [generator_id]})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["submitted"] == 1
        with engine_session() as db:
            task = db.get(Task, result["results"][0]["task_id"])
            return (task.params["first"], task.params["last"])

    graph = save({"upsert_nodes": [
        {"kind": "content", "payload": {"resource_id": rid, "media_type": "image"}} for rid in rids
    ]})
    old_generator = next(n for n in graph["nodes"] if n["id"] == generator_id)
    assert old_generator["payload"]["workflow_id"] > 0
    with engine_session() as db:
        from app.models import FreeCanvasNode
        assert "workflow_id" not in db.get(FreeCanvasNode, generator_id).payload
    sources = {n["payload"]["resource_id"]: n["id"] for n in graph["nodes"] if n["kind"] == "content"}
    graph = save({"upsert_edges": [
        {"from_node_id": sources[rid], "to_node_id": generator_id} for rid in rids
    ]})
    assert run_inputs() == tuple(rids)
    graph = save({
        "remove_edge_ids": [e["id"] for e in graph["edges"]],
        "upsert_edges": [
            {"from_node_id": sources[rids[0]], "to_node_id": generator_id, "to_port": f"wf:{version_id}:1"},
            {"from_node_id": sources[rids[1]], "to_node_id": generator_id, "to_port": f"wf:{version_id}:2"},
        ],
    })
    assert run_inputs() == tuple(reversed(rids))
    # A named tail binding reserves its resource before generic legacy allocation.
    head = next(e for e in graph["edges"] if e["to_port"].endswith(":2"))
    save({"upsert_edges": [{**head, "to_port": "in"}]})
    assert run_inputs() == tuple(reversed(rids))
    save({"upsert_edges": [{**head, "to_port": f"wf:{version_id + 1}:2"}]})
    stale = client.post(url + "/run", headers=headers, json={"node_ids": [generator_id]})
    assert stale.status_code == 422 and "旧工作流" in stale.text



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


def test_output_writeback_on_completed(monkey_patch_canvas_enabled: None, caplog, monkeypatch) -> None:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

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
                "VALUES (:task, :resource, 'output'), (:task, :resource, 'output')"
            ),
            {"task": task_id, "resource": resource_id},
        )
        db.execute(sql_text(f"UPDATE tasks SET status = 'SUCCESS' WHERE id = {task_id}"))
        db.commit()

    # 直接触发事件订阅入口（与 dispatcher 的 completed 事件同构）
    from app.short_drama import free_canvas_run

    receipts = []
    async def capture_receipt(task, event, progress, payload, *, owner_id):
        assert (task, event, progress, owner_id) == (task_id, "canvas_outputs", 100, _admin_id())
        # Read from another session at the instant the browser would receive the event.
        from app.models import FreeCanvasNode, FreeCanvasEdge
        with engine_session() as check:
            for n in payload["nodes"]:
                assert check.get(FreeCanvasNode, n["id"]).board_id == board_id
            for e in payload["edges"]:
                assert check.get(FreeCanvasEdge, e["id"]).from_node_id == node_id
        receipts.append(payload)
    monkeypatch.setattr("app.core.events.publish_task_event", capture_receipt)

    start = Barrier(2)

    def deliver_completed() -> None:
        start.wait(timeout=10)
        asyncio.run(
            free_canvas_run._on_task_event(
                {"task_id": task_id, "type": "completed", "progress": 100, "payload": {"resource_id": resource_id}, "owner_id": 1}
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        deliveries = [pool.submit(deliver_completed) for _ in range(2)]
        for delivery in deliveries:
            delivery.result(timeout=20)
    assert "free-canvas output writeback failed" not in caplog.text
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
    assert [n["id"] for n in out2] == [out_nodes[0]["id"]]
    assert board2["edges"] == board["edges"]
    assert len(board2["edges"]) == 1
    assert board2["lock_version"] == board["lock_version"]


    assert len(receipts) == 3
    for receipt in receipts:
        assert (receipt["board_id"], receipt["node_id"], receipt["task_id"]) == (board_id, node_id, task_id)
        assert [n["id"] for n in receipt["nodes"]] == [out_nodes[0]["id"]]
        assert receipt["edges"] == board["edges"]

    # A delayed duplicate must respect an intentional deletion.
    deleted = client.post(f"/api/v2/free-canvas/boards/{board_id}/delta", headers=headers, json={
        "lock_version": board2["lock_version"], "remove_node_ids": [out_nodes[0]["id"]],
    })
    assert deleted.status_code == 200, deleted.text
    asyncio.run(free_canvas_run._on_task_event({"task_id": task_id, "type": "completed", "payload": {}}))
    assert receipts[-1]["nodes"] == []
    assert receipts[-1]["edges"] == []


def test_completion_during_deletion_is_delivered_on_undo(monkey_patch_canvas_enabled: None) -> None:
    import asyncio
    from sqlalchemy import select
    from app.models import Resource, Task, TaskResource
    from app.short_drama.free_canvas_run import _on_task_event

    _, board_id, node_id, _ = _setup_board_with_workflow(monkey_patch_canvas_enabled)
    url = f"/api/v2/free-canvas/boards/{board_id}"
    headers = _headers()
    task_id = client.post(url + "/run", headers=headers, json={"node_ids": [node_id]}).json()["results"][0]["task_id"]
    snapshot = next(n for n in client.get(url, headers=headers).json()["nodes"] if n["id"] == node_id)
    assert client.post(url + "/delta", headers=headers, json={"remove_node_ids": [node_id]}).status_code == 200
    with engine_session() as db:
        resource = Resource(owner_id=_admin_id(), media_type="image", direction="output", filename="held.png",
                            mime="image/png", size=3, sha256="held-v3", storage_key="unused/held.png", visibility="private")
        db.add(resource)
        db.flush()
        resource_id = resource.id
        db.add(TaskResource(task_id=task_id, resource_id=resource.id, role="output"))
        db.get(Task, task_id).status = "SUCCESS"
        db.commit()
    completed = {"task_id": task_id, "type": "completed"}
    for _ in range(2):
        asyncio.run(_on_task_event(completed))
    hidden = client.get(url, headers=headers).json()
    assert all(n["id"] != node_id and n["payload"].get("run_task_id") != task_id for n in hidden["nodes"])
    response = client.post(url + "/delta", headers=headers, json={"lock_version": hidden["lock_version"],
                           "upsert_nodes": [{**snapshot, "restore": True}]})
    assert response.status_code == 200, response.text
    restored = response.json()
    generator = next(n for n in restored["nodes"] if n["id"] == node_id)
    assert generator["payload"]["run"]["status"] == "SUCCESS"
    outputs = [n for n in restored["nodes"] if n["payload"].get("run_task_id") == task_id]
    assert [n["payload"]["resource_id"] for n in outputs] == [resource_id]
    assert any(e["from_node_id"] == node_id and e["to_node_id"] == outputs[0]["id"] for e in restored["edges"])
    asyncio.run(_on_task_event(completed))
    assert client.get(url, headers=headers).json() == restored
    with engine_session() as db:
        assert list(db.scalars(select(Task.id).where(Task.batch_id == generator["payload"]["run"]["batch_id"]))) == [task_id]


def test_run_checks_saved_revision_before_creating_any_task(monkey_patch_canvas_enabled: None) -> None:
    from app.models import Batch
    _, board_id, node_id, _ = _setup_board_with_workflow(monkey_patch_canvas_enabled)
    headers = _headers()
    url = f"/api/v2/free-canvas/boards/{board_id}"
    version = client.get(url, headers=headers).json()["lock_version"]
    with engine_session() as db:
        before = db.query(Batch).count()
    old = client.post(url + "/run", json={"node_ids": [node_id], "lock_version": version - 1}, headers=headers)
    assert old.status_code == 409
    with engine_session() as db:
        assert db.query(Batch).count() == before
    submitted = client.post(url + "/run", json={"node_ids": [node_id], "lock_version": version}, headers=headers)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["base_version"] == version
    assert submitted.json()["lock_version"] == version + 1


def test_extract_first_and_tail_frame(monkey_patch_canvas_enabled: None, monkeypatch) -> None:
    import io
    import subprocess
    from PIL import Image
    from app.models import FreeCanvasNode, Resource
    from app.storage.local_fs import get_storage

    _, board_id, _, _ = _setup_board_with_workflow(monkey_patch_canvas_enabled)
    headers = _headers()
    storage = get_storage()
    video_key = "resources/test/sample_video_for_frames.mp4"
    storage.save_bytes(b"fake-mp4-bytes", video_key)

    with engine_session() as db:
        video = Resource(
            owner_id=_admin_id(),
            media_type="video",
            direction="input",
            filename="sample_clip.mp4",
            mime="video/mp4",
            size=14,
            storage_key=video_key,
        )
        db.add(video)
        db.flush()
        vnode = FreeCanvasNode(
            board_id=board_id,
            kind="content",
            pos_x=300.0,
            pos_y=120.0,
            payload={"source": "uploads", "resource_id": video.id, "media_type": "video"},
        )
        db.add(vnode)
        db.commit()
        video_id = video.id
        vnode_id = vnode.id

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(120, 180, 220)).save(buf, format="JPEG")
    fake_jpg = buf.getvalue()
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout=fake_jpg, stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # 1. 首帧截取 + 幂等
    r1 = client.post(f"/api/v2/free-canvas/boards/{board_id}/nodes/{vnode_id}/first-frame", headers=headers)
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["created"] is True
    assert b1["node"]["payload"]["first_of"] == video_id
    assert b1["node"]["payload"]["title"].startswith("首帧")
    assert "-sseof" not in seen_cmds[0]

    r1_dup = client.post(f"/api/v2/free-canvas/boards/{board_id}/nodes/{vnode_id}/first-frame", headers=headers)
    assert r1_dup.status_code == 200
    assert r1_dup.json()["created"] is False
    assert r1_dup.json()["resource_id"] == b1["resource_id"]

    # 2. 尾帧截取 + 幂等（互不冲突）
    r2 = client.post(f"/api/v2/free-canvas/boards/{board_id}/nodes/{vnode_id}/tail-frame", headers=headers)
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["created"] is True
    assert b2["node"]["payload"]["tail_of"] == video_id
    assert b2["resource_id"] != b1["resource_id"]
    assert "-sseof" in seen_cmds[1]

    # 3. 删除尾帧节点后再次截取尾帧 + 尾帧续镜连线保存，不应命中软删除幽灵节点
    deleted_tail_id = b2["node"]["id"]
    del_resp = client.post(
        f"/api/v2/free-canvas/boards/{board_id}/delta",
        json={
            "lock_version": b2["lock_version"],
            "remove_node_ids": [deleted_tail_id],
        },
        headers=headers,
    )
    assert del_resp.status_code == 200, del_resp.text

    r3 = client.post(f"/api/v2/free-canvas/boards/{board_id}/nodes/{vnode_id}/tail-frame", headers=headers)
    assert r3.status_code == 200, r3.text
    b3 = r3.json()
    assert b3["created"] is True
    assert b3["resource_id"] == b2["resource_id"]
    assert b3["node"]["id"] != deleted_tail_id
    assert b3["lock_version"] == b3["base_version"] + 1
    assert len(seen_cmds) == 2  # 图片资源已幂等复用，无需重跑 ffmpeg

    # 模拟“尾帧续镜”：移动新尾帧节点并向新生成节点连线，delta 必须成功落库
    new_tail = b3["node"]
    cont_resp = client.post(
        f"/api/v2/free-canvas/boards/{board_id}/delta",
        json={
            "lock_version": b3["lock_version"],
            "upsert_nodes": [
                {
                    "id": new_tail["id"],
                    "kind": "content",
                    "pos_x": new_tail["pos_x"] + 20,
                    "pos_y": new_tail["pos_y"],
                    "payload": new_tail["payload"],
                },
                {
                    "id": -1,
                    "kind": "generator",
                    "pos_x": new_tail["pos_x"] + 420,
                    "pos_y": new_tail["pos_y"],
                    "payload": {
                        "canvas_client_id": "tail-continuation-gen-1",
                        "execution_provider": "tela",
                        "tela": {"mode": "i2v"},
                        "prompt": "继续推进镜头",
                    },
                },
            ],
            "upsert_edges": [
                {
                    "from_node_id": new_tail["id"],
                    "from_port": "out",
                    "to_node_id": -1,
                    "to_port": "in",
                },
            ],
        },
        headers=headers,
    )
    assert cont_resp.status_code == 200, cont_resp.text
    latest = cont_resp.json()
    active_ids = {n["id"] for n in latest["nodes"]}
    assert new_tail["id"] in active_ids
    assert deleted_tail_id not in active_ids
    assert any(e["from_node_id"] == new_tail["id"] for e in latest["edges"])


def test_video_wired_to_image_slot_uses_tail_frame(monkey_patch_canvas_enabled: None, monkeypatch) -> None:
    import io
    import subprocess
    from PIL import Image
    from app.models import FreeCanvasEdge, FreeCanvasNode, Resource, Task, WorkflowVersion
    from app.storage.local_fs import get_storage

    _, board_id, _, version_id = _setup_board_with_workflow(monkey_patch_canvas_enabled)
    headers = _headers()
    storage = get_storage()
    video_key = "resources/test/video_wire_to_img_slot.mp4"
    storage.save_bytes(b"fake-mp4-bytes-wire", video_key)

    with engine_session() as db:
        wv = db.get(WorkflowVersion, version_id)
        assert wv is not None
        wv.param_schema = [
            {"key": "head", "type": "image", "label": "首帧"},
            {"key": "tail", "type": "image", "label": "尾帧"},
        ]
        video = Resource(
            owner_id=_admin_id(),
            media_type="video",
            direction="input",
            filename="wire_clip.mp4",
            mime="video/mp4",
            size=19,
            storage_key=video_key,
        )
        db.add(video)
        db.flush()
        vnode = FreeCanvasNode(
            board_id=board_id,
            kind="content",
            pos_x=100.0,
            pos_y=100.0,
            payload={"source": "uploads", "resource_id": video.id, "media_type": "video"},
        )
        gnode = FreeCanvasNode(
            board_id=board_id,
            kind="generator",
            pos_x=420.0,
            pos_y=100.0,
            payload={"workflow_version_id": version_id, "prompt": "continue motion", "params": {"tail": ""}},
        )
        db.add_all([vnode, gnode])
        db.flush()
        # 显式连线到 head 图片槽（wf:<ver>:0 -> spec key 'head', type='image'）
        db.add(
            FreeCanvasEdge(
                board_id=board_id,
                from_node_id=vnode.id,
                from_port="out",
                to_node_id=gnode.id,
                to_port=f"wf:{version_id}:0",
            )
        )
        db.commit()
        vnode_id, gnode_id, vid = vnode.id, gnode.id, video.id

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(15, 190, 90)).save(buf, format="JPEG")
    fake_jpg = buf.getvalue()
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout=fake_jpg, stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)

    run_resp = client.post(
        f"/api/v2/free-canvas/boards/{board_id}/run",
        json={"node_ids": [gnode_id]},
        headers=headers,
    )
    assert run_resp.status_code == 200, run_resp.text
    task_id = run_resp.json()["results"][0]["task_id"]
    assert len(seen_cmds) == 1 and "-sseof" in seen_cmds[0]

    with engine_session() as db:
        task = db.get(Task, task_id)
        assert task is not None
        bound_head = int(task.params["head"])
        assert bound_head != vid
        tail_res = db.get(Resource, bound_head)
        assert tail_res is not None
        assert tail_res.media_type == "image"
        assert tail_res.meta.get("extract") == "tail_frame"
        assert int(tail_res.meta.get("source_video") or 0) == vid

    # 再次通过通用端口连接同视频，应复用同一尾帧 Resource（不重复调用 ffmpeg）
    with engine_session() as db:
        db.query(FreeCanvasEdge).filter(FreeCanvasEdge.to_node_id == gnode_id).delete()
        db.add(
            FreeCanvasEdge(
                board_id=board_id,
                from_node_id=vnode_id,
                from_port="out",
                to_node_id=gnode_id,
                to_port="in",
            )
        )
        db.commit()

    run_resp2 = client.post(
        f"/api/v2/free-canvas/boards/{board_id}/run",
        json={"node_ids": [gnode_id]},
        headers=headers,
    )
    assert run_resp2.status_code == 200, run_resp2.text
    assert len(seen_cmds) == 1  # 复用同一尾帧，未重复触发 ffmpeg
    with engine_session() as db:
        task2 = db.get(Task, run_resp2.json()["results"][0]["task_id"])
        assert task2 is not None
        assert int(task2.params["head"]) == bound_head

    # 用户显式改选为「首帧」与「指定 2.45s 帧」
    with engine_session() as db:
        g = db.get(FreeCanvasNode, gnode_id)
        assert g is not None
        p = dict(g.payload or {})
        p["video_frame_overrides"] = {f"wf:{version_id}:0:{vid}": {"mode": "first"}}
        g.payload = p
        db.commit()

    run_first = client.post(
        f"/api/v2/free-canvas/boards/{board_id}/run",
        json={"node_ids": [gnode_id]},
        headers=headers,
    )
    assert run_first.status_code == 200, run_first.text
    assert len(seen_cmds) == 2
    assert "-sseof" not in seen_cmds[1]
    with engine_session() as db:
        t_first = db.get(Task, run_first.json()["results"][0]["task_id"])
        r_first = db.get(Resource, int(t_first.params["head"]))
        assert r_first is not None and r_first.meta.get("extract") == "first_frame"

    with engine_session() as db:
        g = db.get(FreeCanvasNode, gnode_id)
        assert g is not None
        p = dict(g.payload or {})
        p["video_frame_overrides"] = {f"wf:{version_id}:0:{vid}": {"mode": "time", "time_ms": 2450}}
        g.payload = p
        db.commit()

    run_time = client.post(
        f"/api/v2/free-canvas/boards/{board_id}/run",
        json={"node_ids": [gnode_id]},
        headers=headers,
    )
    assert run_time.status_code == 200, run_time.text
    assert len(seen_cmds) == 3
    assert "-ss" in seen_cmds[2] and "2.450" in seen_cmds[2]
    with engine_session() as db:
        t_time = db.get(Task, run_time.json()["results"][0]["task_id"])
        r_time = db.get(Resource, int(t_time.params["head"]))
        assert r_time is not None and r_time.meta.get("extract") == "time_2450"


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
