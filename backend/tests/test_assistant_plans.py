"""D 期测试：计划单 Plan Run（goal-11b221bb A-25）。

覆盖 docs/v4 §7 D 行验收：
- 校验：步型/工具注册/依赖向前/占位符向前/步数上限；未注册工具拒绝；
- draft_plan 工具（经 run_turn）：计划卡数据生成，run/step 落库（awaiting_approval）；
- 执行器：read/deliver 端到端（S11 缩型）；act 步建提案并挂起（awaiting_confirmation）；
  confirm 后 resume 继续；失败策略三态（stop/skip/retry2 只读重试）；
- 路由：plans/{id} GET + start/pause/resume/cancel；越权 404。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import (
    AIProviderConfig,
    AssistantAction,
    AssistantConversation,
    AssistantPlanRun,
    AssistantPlanStep,
    User,
)

client = TestClient(app)
ADMIN = {"username": "admin", "password": "admin123"}


def _token(username: str = "admin", password: str = "admin123") -> str:
    return client.post("/api/v1/auth/login", json={"username": username, "password": password}).json()["access_token"]


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _db_rows():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def plan_enabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "assistant_enabled", True)
    monkeypatch.setattr(settings, "assistant_tools_enabled", "plan")
    yield


def _admin_user() -> Any:  # noqa: ANN401
    from types import SimpleNamespace

    with SessionLocal() as db:
        row = db.query(User).filter(User.username == "admin").first()
        if row is None:
            row = SimpleNamespace(id=1, role="admin")
        return SimpleNamespace(id=row.id, role=getattr(row, "role", "admin"))


def _conversation(db, owner_id: int) -> AssistantConversation:
    row = db.query(AssistantConversation).filter(AssistantConversation.owner_id == owner_id).first()
    if row is None:
        row = AssistantConversation(owner_id=owner_id, title="plan-test")
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


# ------------------------------------------------------- 校验（plans.validate_plan_steps）

class TestPlanValidation:
    def test_rejects_unknown_tool(self) -> None:
        from app.assistant import plans

        with pytest.raises(plans.PlanError) as ei:
            plans.validate_plan_steps([
                {"step_type": "read", "tool": "not_a_tool", "title": "x"},
            ])
        assert "只读" in str(ei.value)

    def test_rejects_act_with_read_tool(self) -> None:
        from app.assistant import plans

        with pytest.raises(plans.PlanError) as ei:
            plans.validate_plan_steps([
                {"step_type": "act", "tool": "list_tasks", "title": "x"},
            ])
        assert "act" in str(ei.value)

    def test_rejects_forward_reference(self) -> None:
        from app.assistant import plans

        with pytest.raises(plans.PlanError) as ei:
            plans.validate_plan_steps([
                {"step_type": "read", "tool": "list_tasks", "title": "x", "args": {"keyword": "{{step2.result}}"}},
                {"step_type": "deliver", "title": "end"},
            ])
        assert "更早" in str(ei.value)

    def test_rejects_too_many_steps(self) -> None:
        from app.assistant import plans

        steps = [{"step_type": "read", "tool": "storage_usage", "title": f"s{i}"} for i in range(9)]
        with pytest.raises(plans.PlanError) as ei:
            plans.validate_plan_steps(steps)
        assert "最多" in str(ei.value)

    def test_appends_deliver_and_accepts_valid(self) -> None:
        from app.assistant import plans

        out = plans.validate_plan_steps([
            {"step_type": "read", "tool": "list_tasks", "title": "查任务", "args": {"limit": 5}},
            {"step_type": "deliver", "title": "end"},
        ])
        assert out[0]["step_type"] == "read"
        assert out[-1]["step_type"] == "deliver"


# ------------------------------------------------------- draft_plan 工具（经 service handler）

class TestDraftPlanTool:
    def test_draft_creates_run_and_steps(self, plan_enabled) -> None:
        from app.assistant import plans

        admin = _admin_user()
        with SessionLocal() as db:
            conv = _conversation(db, admin.id)
            steps = [
                {"step_type": "read", "tool": "list_tasks", "title": "查最近任务", "args": {"limit": 5}},
                {"step_type": "deliver", "title": "汇总"},
            ]
            run = plans.create_plan(db, conv.id, admin.id, "检查任务", steps, "stop")
            db.commit()
            assert run.id > 0
            assert run.status == "awaiting_approval"
            rows = db.query(AssistantPlanStep).filter(AssistantPlanStep.run_id == run.id).order_by(AssistantPlanStep.step_no).all()
            assert [r.step_type for r in rows] == ["read", "deliver"]

    def test_draft_rejects_invalid(self, plan_enabled) -> None:
        from app.assistant import plans

        admin = _admin_user()
        with SessionLocal() as db:
            conv = _conversation(db, admin.id)
            with pytest.raises(plans.PlanError):
                plans.create_plan(db, conv.id, admin.id, "坏计划", [{"step_type": "act", "tool": "does_not_exist"}], "stop")
            db.rollback()

    def test_run_turn_draft_plan_creates_plan(self, monkeypatch, fake_provider_plan, plan_enabled) -> None:
        """端到端缩型：LLM 产出 draft_plan 调用 → run 落库 + trace plan 事件。"""
        # 准备会话
        token = _token()
        resp = client.post("/api/v2/assistant/conversations", json={"title": "plan-e2e"}, headers=_headers(token))
        assert resp.status_code == 201, resp.text
        conv_id = resp.json()["id"]

        # LLM 脚本：第一轮调 draft_plan，第二轮收口
        calls_box: list[dict] = []

        class _Msg:
            def __init__(self, tool_calls=None, content=""):
                self.tool_calls = tool_calls or []
                self.content = content

        plan_args = {
            "goal": "查看今天的任务",
            "steps": [
                {"step_type": "read", "tool": "list_tasks", "title": "拉取任务", "args": {"limit": 5, "since_days": 1}},
                {"step_type": "deliver", "title": "汇总给用户"},
            ],
        }

        def fake_chat(db, user, provider_config, messages, tools):
            calls_box.append({"messages": messages, "tools": tools})
            idx = len(calls_box)
            if idx == 1:
                msg = _Msg(tool_calls=[{"id": "c1", "function": {"name": "draft_plan", "arguments": __import__("json").dumps(plan_args, ensure_ascii=False)}}])
            else:
                msg = _Msg(content="已生成计划，请在计划卡上确认。")
            return msg.__dict__, 10, 5

        monkeypatch.setattr("app.assistant.service._chat_call", fake_chat)

        resp = client.post(
            f"/api/v2/assistant/conversations/{conv_id}/messages",
            json={"content": "帮我规划一下查看今天的任务", "stream": False},
            headers=_headers(token),
        )
        assert resp.status_code == 200, resp.text
        trace = resp.json()["trace"]
        assert any(t.get("name") == "draft_plan" and t.get("status") == "ok" for t in trace)
        assert any(t.get("status") == "plan" and t.get("plan_id") for t in trace)

        with SessionLocal() as db:
            run = db.query(AssistantPlanRun).filter(AssistantPlanRun.conversation_id == conv_id).first()
            assert run is not None
            assert run.status == "awaiting_approval"
            assert run.steps and run.steps[0]["tool"] == "list_tasks"


@pytest.fixture()
def fake_provider_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    """复用 fake-provider 行（同 chat 测试），并把 provider() 指向它。"""
    with SessionLocal() as db:
        row = db.query(AIProviderConfig).filter(AIProviderConfig.name == "fake-provider").first()
        if row is None:
            row = AIProviderConfig(
                name="fake-provider", provider="openai_compatible",
                base_url="http://example.invalid/v1", model="fake-model",
                api_key_encrypted="x", enabled=True, is_default=True,
                timeout_seconds=5, max_tokens=256,
            )
            db.add(row)
            db.commit()
            db.refresh(row)
        captured = row
    import app.assistant.service as service

    monkeypatch.setattr(service, "provider", lambda db_, provider_id: captured)


# ------------------------------------------------------- 执行器 runner

class TestPlanRunner:
    def test_read_deliver_e2e(self, plan_enabled) -> None:
        """S11 缩型：read（list_tasks）→ deliver 自动汇总 → done。"""
        from app.assistant import plan_runner, plans

        admin = _admin_user()
        with SessionLocal() as db:
            conv = _conversation(db, admin.id)
            run = plans.create_plan(db, conv.id, admin.id, "查任务汇总", [
                {"step_type": "read", "tool": "list_tasks", "title": "拉取", "args": {"limit": 3}},
                {"step_type": "deliver", "title": "汇总"},
            ], "stop")
            run.status = "running"
            run.started_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
            db.commit()
            run_id = run.id

        plan_runner.run_plan(SessionLocal(), run_id)

        with SessionLocal() as db:
            run = db.get(AssistantPlanRun, run_id)
            assert run.status == "done"
            rows = {r.step_no: r for r in db.query(AssistantPlanStep).filter(AssistantPlanStep.run_id == run_id).all()}
            assert rows[1].status == "done"
            assert rows[1].result is not None
            assert rows[2].status == "done"

    def test_act_pauses_for_confirmation_then_resume(self, plan_enabled) -> None:
        """act 步：建 pending 提案 → run paused；confirm 后 resume 跑完 deliver。"""
        from app.assistant import plan_runner, plans

        admin = _admin_user()
        with SessionLocal() as db:
            # 独立 probe 类型：自建（不依赖其他测试文件的字母序）
            from app.models import GenerationType, WorkflowVersion

            gt = db.query(GenerationType).filter(GenerationType.code == "probe_t2i_plan").first()
            if gt is None:
                gt = GenerationType(
                    media_type="image", code="probe_t2i_plan", name="探测文生图(计划)",
                    param_template=[
                        {"key": "prompt", "type": "text", "label": "提示词", "required": True},
                        {"key": "width", "type": "image_width", "label": "宽", "default": 720},
                        {"key": "height", "type": "image_height", "label": "高", "default": 1280},
                    ],
                    menu_order=99, enabled=True,
                )
                db.add(gt)
                db.flush()
            # 工作流版本创建逻辑（对齐 test_assistant_actions._seed_t2i_workflow，幂等）
            from app.models import Workflow

            wf = db.query(Workflow).filter(Workflow.name == "probe-t2i-plan-wf").first()
            if wf is None:
                wf = Workflow(owner_id=admin.id, generation_type_id=gt.id, name="probe-t2i-plan-wf", media_type="image", status="active")
                db.add(wf)
                db.flush()
                schema = [
                    {"key": "prompt", "type": "text", "label": "提示词", "required": True},
                    {"key": "width", "type": "image_width", "label": "宽", "default": 720},
                    {"key": "height", "type": "image_height", "label": "高", "default": 1280},
                ]
                ver = WorkflowVersion(workflow_id=wf.id, version=1, param_schema=schema, api_json={"nodes": {}}, ui_json={})
                db.add(ver)
                db.flush()
                wf.current_version_id = ver.id
                gt.default_workflow_id = wf.id
            conv = _conversation(db, admin.id)
            run = plans.create_plan(db, conv.id, admin.id, "两步生成", [
                {"step_type": "act", "tool": "draft_generation", "title": "生成一张", "args": {"code": "probe_t2i_plan", "params": {"prompt": "计划卡猫"}}},
                {"step_type": "deliver", "title": "汇总"},
            ], "stop")
            run.status = "running"
            run.started_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
            db.commit()
            run_id = run.id

        plan_runner.run_plan(SessionLocal(), run_id)

        with SessionLocal() as db:
            run = db.get(AssistantPlanRun, run_id)
            assert run.status == "paused"  # act 挂起等确认
            action = (
                db.query(AssistantAction)
                .filter(
                    AssistantAction.conversation_id == run.conversation_id,
                    AssistantAction.action_type == "submit_generation",
                    AssistantAction.status == "pending",
                )
                .order_by(AssistantAction.id.desc())
                .first()
            )
            assert action is not None
            assert action.status == "pending"
            action_id = action.id

        # confirm 提案 → resume
        confirm = client.post(f"/api/v2/assistant/actions/{action_id}/confirm", json={}, headers=_headers(_token()))
        assert confirm.status_code == 200, confirm.text

        from app.assistant import plans as plans_svc

        with SessionLocal() as db:
            run = db.get(AssistantPlanRun, run_id)
            plans_svc.transition(db, run, "resume", SimpleNamespace(id=admin.id))
        plan_runner.run_plan(SessionLocal(), run_id)

        with SessionLocal() as db:
            run = db.get(AssistantPlanRun, run_id)
            assert run.status == "done"
            rows = {r.step_no: r for r in db.query(AssistantPlanStep).filter(AssistantPlanStep.run_id == run_id).all()}
            assert rows[1].status == "done"
            # act 步最终结果 = action 执行结果（含 batch_id/task_ids）
            act_value = (rows[1].result or {}).get("value") or {}
            assert act_value.get("batch_id") or act_value.get("task_ids")
            assert rows[2].status == "done"

    def test_failure_policy_stop_and_skip_and_retry(self, plan_enabled) -> None:
        """失败策略三态：stop 停住；skip 跳过继续；retry2 只读重试后成功。"""
        from app.assistant import plan_runner, plans
        from app.assistant.tools import registry

        admin = _admin_user()
        original_dispatch = registry.dispatch
        try:
            # 稳定失败包装：stop/skip 用
            def stable_fail(db, user, name, args):
                if name == "storage_usage":
                    return {"ok": False, "code": "flaky", "message": "稳定失败"}
                return original_dispatch(db, user, name, args)

            # 只读工具第一次失败第二次成功（retry2 用）
            flips = {"n": 0}

            def flaky(db, user, name, args):  # noqa: F811 - 作用域不同步
                if name == "storage_usage":
                    flips["n"] += 1
                    if flips["n"] == 1:
                        return {"ok": False, "code": "flaky", "message": "临时失败"}
                return original_dispatch(db, user, name, args)

            # --- stop ---
            registry.dispatch = stable_fail  # type: ignore[assignment]
            with SessionLocal() as db:
                run = plans.create_plan(db, _conversation(db, admin.id).id, admin.id, "stop 策略", [
                    {"step_type": "read", "tool": "storage_usage", "title": "会失败"},
                    {"step_type": "deliver", "title": "汇总"},
                ], "stop")
                run.status = "running"
                db.commit()
                stop_id = run.id
            plan_runner.run_plan(SessionLocal(), stop_id)
            with SessionLocal() as db:
                assert db.get(AssistantPlanRun, stop_id).status == "failed"

            # --- skip ---
            with SessionLocal() as db:
                run = plans.create_plan(db, _conversation(db, admin.id).id, admin.id, "skip 策略", [
                    {"step_type": "read", "tool": "storage_usage", "title": "会失败"},
                    {"step_type": "deliver", "title": "汇总"},
                ], "skip")
                run.status = "running"
                db.commit()
                skip_id = run.id
            plan_runner.run_plan(SessionLocal(), skip_id)
            with SessionLocal() as db:
                run = db.get(AssistantPlanRun, skip_id)
                assert run.status == "done"
                rows = {r.step_no: r for r in db.query(AssistantPlanStep).filter(AssistantPlanStep.run_id == skip_id).all()}
                assert rows[1].status == "failed"  # skip 不改变失败行状态，只是继续
                assert rows[2].status == "done"

            # --- retry2：第二次成功 ---
            registry.dispatch = flaky  # type: ignore[assignment]
            flips["n"] = 0
            with SessionLocal() as db:
                run = plans.create_plan(db, _conversation(db, admin.id).id, admin.id, "retry 策略", [
                    {"step_type": "read", "tool": "storage_usage", "title": "第一次失败"},
                    {"step_type": "deliver", "title": "汇总"},
                ], "retry2")
                run.status = "running"
                db.commit()
                retry_id = run.id
            plan_runner.run_plan(SessionLocal(), retry_id)
            with SessionLocal() as db:
                run = db.get(AssistantPlanRun, retry_id)
                assert run.status == "done"
                rows = {r.step_no: r for r in db.query(AssistantPlanStep).filter(AssistantPlanStep.run_id == retry_id).all()}
                assert rows[1].status == "done"
        finally:
            registry.dispatch = original_dispatch  # type: ignore[assignment]

    def test_pause_and_cancel_routes(self, plan_enabled) -> None:
        """路由：pause/resume/cancel + 越权 404。"""
        from app.assistant import plans

        admin = _admin_user()
        with SessionLocal() as db:
            run = plans.create_plan(db, _conversation(db, admin.id).id, admin.id, "暂停测试", [
                {"step_type": "read", "tool": "storage_usage", "title": "读"},
                {"step_type": "deliver", "title": "汇总"},
            ], "stop")
            db.commit()
            run_id = run.id

        token = _token()
        # 未 approve 前 pause → 409
        r1 = client.post(f"/api/v2/assistant/plans/{run_id}/pause", json={}, headers=_headers(token))
        assert r1.status_code == 409
        # cancel → ok
        r2 = client.post(f"/api/v2/assistant/plans/{run_id}/cancel", json={}, headers=_headers(token))
        assert r2.status_code == 200 and r2.json()["status"] == "cancelled"
        # 他人访问 → 404
        client.post("/api/v1/users", json={"username": "peeper_plan", "password": "user12345", "role": "user"}, headers=_headers(token))
        r3 = client.post(f"/api/v2/assistant/plans/{run_id}/cancel", json={}, headers=_headers(_token("peeper_plan", "user12345")))
        assert r3.status_code == 404

    def test_get_plan_route(self, plan_enabled) -> None:
        from app.assistant import plans

        admin = _admin_user()
        with SessionLocal() as db:
            run = plans.create_plan(db, _conversation(db, admin.id).id, admin.id, "查询测试", [
                {"step_type": "read", "tool": "list_tasks", "title": "查", "args": {"limit": 2}},
                {"step_type": "deliver", "title": "汇总"},
            ], "stop")
            db.commit()
            run_id = run.id
        r = client.get(f"/api/v2/assistant/plans/{run_id}", headers=_headers(_token()))
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "awaiting_approval"
        assert len(body["steps"]) == 2
        assert body["steps"][0]["tool"] == "list_tasks"
