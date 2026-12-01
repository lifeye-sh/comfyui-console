"""Phase 4 回归测试：自由画布 AI 助手工具集注册、前端桥接 canvas_op 与确认提案。"""
from __future__ import annotations

import time
import pytest

from app.assistant.tools import canvas, registry
from app.db import SessionLocal
from app.models import Resource, User


@pytest.fixture
def db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.rollback()
        db.close()


def test_canvas_tools_registered_by_level():
    l0 = set(registry.tool_names_for_role("user", "l0"))
    l1 = set(registry.tool_names_for_role("user", "l1"))
    assert "get_canvas_state" in l0
    assert "canvas_upsert_nodes" not in l0
    for name in (
        "canvas_add_assets",
        "canvas_upsert_nodes",
        "canvas_connect_nodes",
        "canvas_layout_nodes",
        "canvas_build_pipeline",
        "canvas_run_nodes",
        "canvas_delete_nodes",
    ):
        assert name in l1


def test_canvas_bridge_tools_produce_canvas_op(db_session):
    user = User(username=f"p4_u_{time.time_ns()}", password_hash="x", role="user")
    db_session.add(user)
    db_session.commit()

    res = Resource(
        owner_id=user.id,
        filename="demo.png",
        media_type="image",
        mime="image/png",
        size=1024,
        storage_key="demo/demo.png",
        direction="input",
    )
    db_session.add(res)
    db_session.commit()

    out = canvas.canvas_add_assets(db_session, user, {"board_id": 1, "resource_ids": [res.id]})
    assert out["ok"] is True
    assert out["canvas_op"]["op"] == "add_assets"
    assert out["canvas_op"]["assets"][0]["resource_id"] == res.id

    pipe = canvas.canvas_build_pipeline(
        db_session,
        user,
        {
            "board_id": 1,
            "label": "文生图到视频",
            "nodes": [
                {"client_key": "n1", "kind": "generator", "prompt": "古风少女"},
                {"client_key": "n2", "kind": "generator", "prompt": "镜头推近"},
            ],
            "edges": [{"source": "n1", "target": "n2"}],
        },
    )
    assert pipe["ok"] is True
    assert pipe["canvas_op"]["op"] == "build_pipeline"


def test_canvas_run_and_delete_require_confirmation(db_session):
    user = User(username=f"p4_act_{time.time_ns()}", password_hash="x", role="user")
    db_session.add(user)
    db_session.commit()

    run_res = canvas.canvas_run_nodes(db_session, user, {"board_id": 2, "node_ids": [10, 11]})
    assert run_res["ok"] is True
    assert run_res["action_required"] is True
    assert run_res["action_type"] == "canvas_run_nodes"

    del_res = canvas.canvas_delete_nodes(db_session, user, {"board_id": 2, "node_ids": [10]})
    assert del_res["ok"] is True
    assert del_res["action_required"] is True
    assert del_res["action_type"] == "canvas_delete_nodes"
