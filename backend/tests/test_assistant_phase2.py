"""Phase 2 回归测试：真流式 SSE 事件顺序与历史消息 Action/Plan 快照还原。"""
from __future__ import annotations

import time
import pytest

from app.api.v2 import assistant as assistant_api
from app.assistant import service
from app.config import settings
from app.db import SessionLocal
from app.models import (
    AIProviderConfig,
    AssistantAction,
    AssistantConversation,
    AssistantMessage,
    AssistantPlanRun,
    User,
)


@pytest.fixture
def db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.rollback()
        db.close()


def test_list_messages_includes_action_and_plan_snapshots(db_session, monkeypatch):
    monkeypatch.setattr(settings, "assistant_enabled", True)
    user = User(username=f"p2_hist_{time.time_ns()}", password_hash="x", role="user")
    db_session.add(user)
    db_session.commit()

    conv = AssistantConversation(owner_id=user.id, title="快照测试")
    db_session.add(conv)
    db_session.commit()

    act = AssistantAction(
        conversation_id=conv.id,
        owner_id=user.id,
        action_type="submit_generation",
        payload={"draft": {"count": 2}},
        status="confirmed",
        result={"batch_id": 7, "task_ids": [11, 12]},
        idempotency_key=f"p2-k-{time.time_ns()}",
    )
    plan = AssistantPlanRun(
        conversation_id=conv.id,
        owner_id=user.id,
        goal="测试计划还原",
        steps=[{"step_type": "deliver", "tool": None, "title": "汇总", "args": {}}],
        status="awaiting_approval",
    )
    db_session.add_all([act, plan])
    db_session.commit()

    msg = AssistantMessage(
        conversation_id=conv.id,
        role="assistant",
        content="请确认",
        meta_json={"trace": [{"action_id": act.id}, {"plan_id": plan.id}]},
    )
    db_session.add(msg)
    db_session.commit()

    items = assistant_api.list_messages(conv.id, user, db_session)
    assert len(items) == 1
    assert items[0].meta["actions"][0]["action_id"] == act.id
    assert items[0].meta["actions"][0]["status"] == "confirmed"
    assert items[0].meta["plans"][0]["plan_id"] == plan.id
    assert items[0].meta["plans"][0]["goal"] == "测试计划还原"


def test_run_turn_stream_emits_tool_before_tokens(db_session, monkeypatch):
    monkeypatch.setattr(settings, "assistant_enabled", True)
    user = User(username=f"p2_stream_{time.time_ns()}", password_hash="x", role="user")
    db_session.add(user)
    p = AIProviderConfig(
        name=f"p2-llm-{time.time_ns()}",
        base_url="https://example.com/v1",
        model="gpt-test",
        api_key_encrypted="enc",
        enabled=True,
        is_default=True,
    )
    db_session.query(AIProviderConfig).update({"is_default": False})
    db_session.add(p)
    db_session.commit()

    conv = AssistantConversation(owner_id=user.id, title="流式测试")
    db_session.add(conv)
    db_session.commit()

    calls = {"n": 0}

    def fake_chat_call(db, u, cfg, messages, tools):
        calls["n"] += 1
        if calls["n"] == 1:
            return (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "c1", "type": "function", "function": {"name": "get_workspace_overview", "arguments": "{}"}}
                    ],
                },
                10,
                5,
            )
        return ({"role": "assistant", "content": "你好，这是流式测试回答。"}, 20, 10)

    monkeypatch.setattr(service, "_chat_call", fake_chat_call)
    events = list(
        service.run_turn_stream(
            db_session,
            user,
            conv,
            "看看总览",
            context_page="/v2/canvas",
            workspace_context={"board_id": 99},
            attachments=[123],
        )
    )
    kinds = [k for k, _ in events]
    assert "tool" in kinds
    assert "token" in kinds
    assert kinds.index("tool") < kinds.index("token")
    assert kinds[-1] == "done"
