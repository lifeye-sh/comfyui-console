"""Phase 1 回归测试：并发 ContextVar 隔离、_budget_result 安全裁剪、Plan 恢复与僵尸巡检、独立模型与多轮动作记忆。"""
from __future__ import annotations

import json
import threading
import time

import pytest

from app.db import SessionLocal
from app.assistant import plan_runner, service
from app.assistant.tools import registry
from app.models import (
    AIProviderConfig,
    AssistantAction,
    AssistantConversation,
    AssistantMessage,
    AssistantPlanRun,
    AssistantPlanStep,
    Setting,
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


def test_plan_handler_contextvar_isolated_across_threads():
    results: dict[str, dict] = {}
    barrier = threading.Barrier(2)

    def worker(tag: str) -> None:
        token = registry.set_plan_handler(lambda db, user, args: {"ok": True, "tag": tag})
        try:
            barrier.wait(timeout=3)
            time.sleep(0.02 if tag == "A" else 0.0)
            results[tag] = registry._effective_plan_handler()(None, None, {})  # type: ignore[arg-type]
        finally:
            registry.reset_plan_handler(token)

    t1 = threading.Thread(target=worker, args=("A",))
    t2 = threading.Thread(target=worker, args=("B",))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert results["A"]["tag"] == "A"
    assert results["B"]["tag"] == "B"
    # reset 后回到默认占位
    fallback = registry._effective_plan_handler()(None, None, {})  # type: ignore[arg-type]
    assert fallback["ok"] is False and fallback["code"] == "plan_unavailable"


def test_budget_result_handles_oversized_nested_json_safely():
    huge = {
        "ok": True,
        "total": 50,
        "data": [{"id": i, "prompt": "中文提示词" * 120, "nested": {"x": "a" * 500}} for i in range(30)],
    }
    budgeted = service._budget_result(huge)
    assert budgeted["ok"] is True
    assert budgeted["truncated"] is True
    encoded = json.dumps(budgeted, ensure_ascii=False)
    assert len(encoded.encode("utf-8")) <= 2200
    assert json.loads(encoded)["truncated"] is True


def test_resolve_provider_prefers_assistant_setting(db_session):
    suffix = time.time_ns()
    p_default = AIProviderConfig(
        name=f"default-llm-{suffix}",
        base_url="https://example.com/v1",
        model="gpt-default",
        api_key_encrypted="enc",
        enabled=True,
        is_default=True,
    )
    p_fast = AIProviderConfig(
        name=f"assistant-fast-llm-{suffix}",
        base_url="https://example.com/v1",
        model="gpt-fast",
        api_key_encrypted="enc",
        enabled=True,
        is_default=False,
    )
    db_session.query(AIProviderConfig).update({"is_default": False})
    db_session.query(Setting).filter(Setting.key == "assistant_provider_config_id").delete()
    db_session.add_all([p_default, p_fast])
    db_session.commit()

    # 未配置时走默认
    assert service._resolve_provider(db_session).id == p_default.id

    # 配置专属模型后优先使用
    db_session.add(Setting(key="assistant_provider_config_id", value=p_fast.id))
    db_session.commit()
    assert service._resolve_provider(db_session).id == p_fast.id

    # 专属模型停用时自动回退默认
    p_fast.enabled = False
    db_session.commit()
    assert service._resolve_provider(db_session).id == p_default.id

    # 清理专属设置避免污染后续测试
    db_session.query(Setting).filter(Setting.key == "assistant_provider_config_id").delete()
    db_session.commit()


def test_history_messages_appends_action_and_plan_memory(db_session):
    user = User(username=f"mem_u_{time.time_ns()}", password_hash="x", role="user")
    db_session.add(user)
    db_session.commit()

    conv = AssistantConversation(owner_id=user.id, title="记忆测试")
    db_session.add(conv)
    db_session.commit()

    act = AssistantAction(
        conversation_id=conv.id,
        owner_id=user.id,
        action_type="submit_generation",
        payload={},
        status="confirmed",
        result={"batch_id": 9, "task_ids": [101, 102]},
        idempotency_key="k-mem-1",
    )
    plan = AssistantPlanRun(
        conversation_id=conv.id,
        owner_id=user.id,
        goal="批量生图",
        steps=[],
        status="done",
    )
    db_session.add_all([act, plan])
    db_session.commit()

    db_session.add(
        AssistantMessage(
            conversation_id=conv.id,
            role="assistant",
            content="已生成提案与计划。",
            meta_json={"trace": [{"action_id": act.id}, {"plan_id": plan.id}]},
        )
    )
    db_session.commit()

    msgs = service.history_messages(db_session, conv.id, user.id)
    assert len(msgs) == 1
    assert "批次 #9" in msgs[0]["content"]
    assert "[101, 102]" in msgs[0]["content"]
    assert "批量生图" in msgs[0]["content"]


def test_plan_runner_rehydrates_step_results_and_recovers_orphans(db_session):
    user = User(username=f"plan_rec_u_{time.time_ns()}", password_hash="x", role="user")
    db_session.add(user)
    db_session.commit()

    conv = AssistantConversation(owner_id=user.id, title="恢复测试")
    db_session.add(conv)
    db_session.commit()

    run = AssistantPlanRun(
        conversation_id=conv.id,
        owner_id=user.id,
        goal="恢复测试",
        steps=[
            {"step_type": "read", "tool": "get_workspace_overview", "title": "查总览", "args": {}},
            {"step_type": "deliver", "tool": None, "title": "汇总", "args": {}},
        ],
        status="running",
        current_step=1,
    )
    db_session.add(run)
    db_session.commit()

    step1 = AssistantPlanStep(
        run_id=run.id,
        step_no=1,
        step_type="read",
        tool="get_workspace_overview",
        title="查总览",
        args={},
        status="done",
        result={"value": {"ok": True, "data": {"tasks": 42}}},
    )
    step2 = AssistantPlanStep(
        run_id=run.id,
        step_no=2,
        step_type="deliver",
        tool=None,
        title="汇总",
        args={},
        status="running",
    )
    db_session.add_all([step1, step2])
    db_session.commit()

    # 模拟服务重启：僵尸计划安全置为 paused，running step 回退为 pending
    recovered = plan_runner.recover_orphaned_plans(db_session)
    assert recovered == 1
    db_session.refresh(run)
    db_session.refresh(step2)
    assert run.status == "paused"
    assert step2.status == "pending"

    # 恢复运行：应回填 step1 结果并成功完成 step2 deliver
    run.status = "running"
    db_session.commit()
    plan_runner.run_plan(db_session, run.id)
    db_session.refresh(run)
    assert run.status == "done"
