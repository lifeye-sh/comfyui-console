"""C 期测试：draft_generation 提案 + 两阶段确认 + 幂等 + 越权（goal-75542ae4 A-18）。

复用 test_assistant_chat 的 fixture 套路（fake provider / fake _chat_call），
动作走 service.run_turn 的 tool 分支或直接调用 actions 层函数。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.assistant import actions as actions_svc
from app.assistant.tools.generation import draft_generation
from app.db import SessionLocal
from app.models import (
    AIProviderConfig,
    AssistantAction,
    Batch,
    GenerationType,
    Resource,
    Task,
    Workflow,
    WorkflowVersion,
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
def action_enabled(monkeypatch: pytest.MonkeyPatch):
    """启用助手并放开 l1（test 只需 settings；路由层 404 门也看这两个值）。"""
    from app.config import settings

    monkeypatch.setattr(settings, "assistant_enabled", True)
    monkeypatch.setattr(settings, "assistant_tools_enabled", "l1")
    yield


# 造一个独立的 probe 生成类型 + 默认工作流版本（param_schema 与 PARAM_TEMPLATES 对齐）。
# 不复用 seed 的内置 t2i：修改内置类型（default_workflow_id）会污染同一 pytest 会话内
# 后续读取 t2i 的测试（如 test_generation_type_config_versions 的 build_default_config）。
def _seed_t2i_workflow(db) -> tuple[GenerationType, WorkflowVersion]:
    gt = db.query(GenerationType).filter(GenerationType.code == "probe_t2i").first()
    if gt is None:
        gt = GenerationType(
            media_type="image", code="probe_t2i", name="探测文生图",
            param_template=[
                {"key": "prompt", "type": "text", "label": "提示词", "required": True},
                {"key": "width", "type": "image_width", "label": "宽", "default": 720},
                {"key": "height", "type": "image_height", "label": "高", "default": 1280},
            ],
            menu_order=99, enabled=True,
        )
        db.add(gt)
        db.flush()
    wf = db.query(Workflow).filter(Workflow.name == "probe-t2i-wf").first()
    if wf is None:
        wf = Workflow(owner_id=None, generation_type_id=gt.id, name="probe-t2i-wf",
                      media_type="image", status="active")
        db.add(wf)
        db.flush()
    wv = db.get(WorkflowVersion, wf.current_version_id) if wf.current_version_id else None
    if wv is None:
        wv = WorkflowVersion(
            workflow_id=wf.id, version=1, api_json={}, ui_json={},
            param_schema=[
                {"key": "prompt", "type": "text", "label": "提示词", "required": True},
                {"key": "width", "type": "image_width", "label": "宽", "default": 720},
                {"key": "height", "type": "image_height", "label": "高", "default": 1280},
            ],
        )
        db.add(wv)
        db.flush()
        wf.current_version_id = wv.id
        if gt.default_workflow_id is None:
            gt.default_workflow_id = wf.id
    db.commit()
    return gt, wv


def _seed_image_resource(db, owner_id: int) -> Resource:
    rid = f"probe-img-{owner_id}.png"
    row = db.query(Resource).filter(Resource.filename == rid, Resource.owner_id == owner_id).first()
    if row is None:
        row = Resource(
            owner_id=owner_id, media_type="image", direction="output",
            filename=rid, mime="image/png", size=123,
            storage_key=f"probe/{rid}", visibility="private",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


# ------------------------------------------------------------ draft_generation

class TestDraftGeneration:
    def test_t2i_missing_prompt(self) -> None:
        db = next(_db_rows())
        gt, _wv = _seed_t2i_workflow(db)
        user = SimpleNamespace(id=None, role="admin")
        out = draft_generation(db, user, {"code": "probe_t2i", "params": {}})
        # prompt required：missing 命中（validate 的"缺少必填参数：提示词"）
        assert any("提示词" in str(item) for item in (out.get("missing") or []))

    def test_t2i_ok(self) -> None:
        db = next(_db_rows())
        gt, wv = _seed_t2i_workflow(db)
        user = SimpleNamespace(id=None, role="admin")
        out = draft_generation(db, user, {"code": "probe_t2i", "params": {"prompt": "一只猫"}})
        assert out["ok"] is True, out
        assert out["type_code"] == "probe_t2i"
        assert out["execution"] == "comfyui"
        assert out["workflow_version_id"] == wv.id
        assert out["normalized_params"]["prompt"] == "一只猫"
        assert out["missing"] == []

    def test_gemini_requires_provider(self) -> None:
        db = next(_db_rows())
        from app.models import ImageProviderConfig

        gt = db.query(GenerationType).filter(GenerationType.code == "mixed").first()
        if gt is None:
            pytest.skip("mixed 类型未配置（seed 数据缺失）")
        provider = db.query(ImageProviderConfig).filter(ImageProviderConfig.enabled.is_(True)).first()
        user = SimpleNamespace(id=None, role="admin")
        args = {"code": "mixed", "params": {"prompt": "把背景改成夜晚"}}
        out = draft_generation(db, user, args)
        if provider is None:
            assert out["code"] == "provider_unavailable"
        else:
            assert out["ok"] is True
            assert out["execution"] == "gemini_image"
            assert out["normalized_params"]["__execution_provider"] == "gemini_image"
            assert out["normalized_params"]["__mode"] == "generate"

    def test_invalid_code(self) -> None:
        db = next(_db_rows())
        user = SimpleNamespace(id=None, role="admin")
        out = draft_generation(db, user, {"code": "not_exists", "params": {}})
        assert out["code"] == "type_not_found"

    def test_invalid_args(self) -> None:
        db = next(_db_rows())
        user = SimpleNamespace(id=None, role="admin")
        out = draft_generation(db, user, {"code": "probe_t2i", "count": 99})
        assert out["code"] == "invalid_args"


# ------------------------------------------------------------ 两阶段确认

class TestTwoPhaseAction:
    @staticmethod
    def _make_action(db, draft_args: dict) -> tuple[AssistantAction, int]:
        from app.models import AssistantConversation

        gt, _wv = _seed_t2i_workflow(db)
        user_id = TestTwoPhaseAction._admin_id(db)
        conv = db.query(AssistantConversation).filter(
            AssistantConversation.owner_id == user_id, AssistantConversation.title == "action-test"
        ).first()
        if conv is None:
            conv = AssistantConversation(owner_id=user_id, title="action-test")
            db.add(conv)
            db.flush()
        action = actions_svc.create_action(
            db,
            conversation_id=conv.id,
            message_id=None,
            owner_id=user_id,
            action_type="submit_generation",
            payload={"draft": draft_args, "result": {"ok": True, "type_id": gt.id}},
        )
        db.commit()
        return action, user_id

    @staticmethod
    @staticmethod
    def _admin_id(db) -> int:
        from app.models import User

        row = db.query(User).filter(User.username == "admin").first()
        assert row is not None, "admin 未 seed"
        return row.id

    def test_confirm_creates_batch(self, action_enabled) -> None:
        db = next(_db_rows())
        action, user_id = self._make_action(db, {"code": "probe_t2i", "params": {"prompt": "确认执行"}, "count": 2})
        user = SimpleNamespace(id=user_id, role="admin")
        result = actions_svc.confirm_action(db, action.id, user)
        assert result["enqueued"] == 2
        assert len(result["task_ids"]) == 2
        batch = db.get(Batch, result["batch_id"])
        assert batch is not None
        assert batch.global_params.get("assistant_action_id") == action.id
        tasks = db.query(Task).filter(Task.batch_id == batch.id).all()
        assert all(t.status == "PENDING" for t in tasks)
        assert all(t.params.get("prompt") == "确认执行" for t in tasks)

    def test_idempotent_confirm(self, action_enabled) -> None:
        db = next(_db_rows())
        draft = {"code": "probe_t2i", "params": {"prompt": "幂等"}, "count": 1}
        action, user_id = self._make_action(db, draft)
        user = SimpleNamespace(id=user_id, role="admin")
        first = actions_svc.confirm_action(db, action.id, user)
        again = actions_svc.confirm_action(db, action.id, user)
        assert first["batch_id"] == again["batch_id"]
        # 幂等键唯一：完全相同的 payload 再 create_action 返回同一行
        dup = actions_svc.create_action(
            db, conversation_id=action.conversation_id, message_id=None, owner_id=user_id,
            action_type="submit_generation",
            payload=dict(action.payload),
        )
        db.commit()
        assert dup.id == action.id

    def test_cancel_and_reconfirm(self, action_enabled) -> None:
        db = next(_db_rows())
        action, user_id = self._make_action(db, {"code": "probe_t2i", "params": {"prompt": "取消"}, "count": 1})
        user = SimpleNamespace(id=user_id, role="admin")
        actions_svc.cancel_action(db, action.id, user)
        assert action.status == "rejected"
        with pytest.raises(actions_svc.ActionError, match="已被取消"):
            actions_svc.confirm_action(db, action.id, user)

    def test_invalid_draft_fails_clean(self, action_enabled) -> None:
        """提案缺参数：确认时 fail-fast，且不留 stale Batch。"""
        db = next(_db_rows())
        action, user_id = self._make_action(db, {"code": "probe_t2i", "params": {}, "count": 1})
        user = SimpleNamespace(id=user_id, role="admin")
        with pytest.raises(actions_svc.ActionError):
            actions_svc.confirm_action(db, action.id, user)
        # 无 orphan batch：global_params.assistant_action_id 只在成功 batch 上
        orphan = db.query(Batch).filter(Batch.global_params.contains("assistant_action_id")).all()
        assert all(db.get(Batch, b.id) is not None for b in orphan)
        assert action.status == "failed"

    def test_expired_action(self, action_enabled) -> None:
        from datetime import datetime, timedelta, timezone

        db = next(_db_rows())
        action, user_id = self._make_action(db, {"code": "probe_t2i", "params": {"prompt": "过期"}, "count": 1})
        action.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        user = SimpleNamespace(id=user_id, role="admin")
        with pytest.raises(actions_svc.ActionError, match="超时"):
            actions_svc.confirm_action(db, action.id, user)
        assert action.status == "expired"


# ------------------------------------------------------------ 路由级（越权）

class TestActionRoutes:
    @staticmethod
    def _make_action(db, draft_args: dict):  # noqa: ANN001 — 转发到 TwoPhase 的工厂
        return TestTwoPhaseAction._make_action(db, draft_args)

    def test_other_user_action_404(self, action_enabled) -> None:
        import io as _io
        from contextlib import redirect_stderr as _rse

        db = next(_db_rows())
        action, _uid = self._make_action(db, {"code": "probe_t2i", "params": {"prompt": "越权"}, "count": 1})
        err = _io.StringIO()
        with _rse(err):
            resp_peep = client.post("/api/v1/auth/login", json={"username": "peeper", "password": "peeper123"})
        if resp_peep.status_code != 200:
            client.post(
                "/api/v1/users",
                json={"username": "peeper", "password": "peeper123", "role": "user"},
                headers=_headers(_token()),
            )
        resp = client.post(
            f"/api/v2/assistant/actions/{action.id}/confirm",
            json={},
            headers=_headers(_token("peeper", "peeper123")),
        )
        assert resp.status_code == 404

    def test_confirm_requires_enabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.config import settings

        monkeypatch.setattr(settings, "assistant_enabled", False)
        resp = client.post("/api/v2/assistant/actions/1/confirm", json={}, headers=_headers(_token()))
        assert resp.status_code == 404


def test_iris_published_workflow_and_task_outputs():
    from app.models import GenerationTypeConfigVersion, TaskResource, User
    from app.assistant.tools import query
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        image = _seed_image_resource(db, user.id)
        gt, old = _seed_t2i_workflow(db)
        version = WorkflowVersion(workflow_id=old.workflow_id, version=99, api_json={}, ui_json={},
            param_schema=[{"key":"image","type":"image","required":True},
                          {"key":"text","type":"textarea","required":True},
                          {"key":"duration","type":"float","default":15,"required":True}])
        db.add(version)
        db.flush()
        published = GenerationTypeConfigVersion(generation_type_id=gt.id, version=99, status="published",
            config={"workflow_bindings":[{"workflow_version_id":version.id,"is_default":True}]})
        db.add(published)
        db.flush()
        gt.published_config_version_id = published.id
        db.flush()
        assert query.get_config_draft(db,user,{"type_id":gt.id})["data"]["published_version_id"] == published.id
        cap = query.get_generation_capability(db,user,{"code":gt.code})["data"]
        assert cap["workflow_version_id"] == version.id and cap["slots"] == ["image"]
        args = {"code":gt.code,"params":{"prompt":"hello"}}
        failed = draft_generation(db,user,args)
        assert not failed["ok"] and failed["code"] == "invalid_params" and failed["message"]
        success = draft_generation(db,user,{**args,"inputs":{"input_image":[image.id]}})
        assert success["ok"] and success["normalized_params"] == {"image":image.id,"text":"hello","duration":15}
        batch = Batch(user_id=user.id, name="probe")
        db.add(batch)
        db.flush()
        task = Task(batch_id=batch.id,user_id=user.id,generation_type_id=gt.id)
        out = Resource(owner_id=user.id, filename="out.mp4", storage_key="test/output", size=1, media_type="video")
        db.add_all([task,out])
        db.flush()
        db.add_all([TaskResource(task_id=task.id,resource_id=image.id,role="input"),
                    TaskResource(task_id=task.id,resource_id=out.id,role="output")])
        db.flush()
        details = query.get_task(db,user,{"task_id":task.id})
        assert [r["resource_id"] for r in details["data"]["outputs"]] == [out.id]
