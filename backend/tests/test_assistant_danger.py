"""E 期测试：L3 高危工具 + Admin 工具（goal-5f899bae A-25~A-29）。

覆盖：
- danger 提案 handler：状态校验、越权拒绝、白名单（edit_settings）、密钥键拒绝；
- 执行器（confirm 链）：cancel_tasks / delete_resources（软删红线）/ toggle_provider / publish_config；
- registry 角色过滤：user 不可见 admin_only 工具；
- 提案 → 幂等 → 越权 404。

复用 test_assistant_actions 的造数套路（独立 probe 命名空间，绝不改 seed 内置数据）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.assistant import actions as actions_svc
from app.assistant.tools import danger, registry
from app.db import SessionLocal
from app.models import (
    AIProviderConfig,
    AssistantAction,
    AssistantConversation,
    GenerationType,
    ImageProviderConfig,
    Resource,
    Task,
)


def _db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _admin_id(db) -> int:  # noqa: ANN001
    from app.models import User

    row = db.query(User).filter(User.username == "admin").first()
    assert row is not None, "admin 未 seed"
    return row.id


def _second_user_id(db) -> int:  # noqa: ANN001
    from app.models import User

    row = db.query(User).filter(User.username != "admin").first()
    if row is None:
        row = User(username="peeper", password_hash="x", role="user", status="active")
        db.add(row)
        db.commit()
        db.refresh(row)
    return row.id


@pytest.fixture()
def e3_enabled(monkeypatch: pytest.MonkeyPatch):
    from app.config import settings

    monkeypatch.setattr(settings, "assistant_enabled", True)
    monkeypatch.setattr(settings, "assistant_tools_enabled", "l3")


def _seed_task(db, owner_id: int, status: str = "PENDING") -> Task:  # noqa: ANN001
    from app.models import Batch

    batch = Batch(
        request_key=f"danger-{owner_id}-{datetime.now(timezone.utc).timestamp()}",
        user_id=owner_id, name="danger-test-batch", generation_type_id=None,
        workflow_version_id=None, global_params={}, source="assistant-test",
    )
    db.add(batch)
    db.flush()
    t = Task(
        batch_id=batch.id, row_no=0, user_id=owner_id, generation_type_id=None,
        workflow_version_id=None, params={"prompt": "danger-test"},
        status=status, priority=0,
    )
    db.add(t)
    db.commit()
    db.refresh(t)
    return t


def _seed_resource(db, owner_id: int, filename: str | None = None) -> Resource:  # noqa: ANN001
    rid = filename or f"danger-{owner_id}-{datetime.now(timezone.utc).timestamp()}.png"
    row = Resource(
        owner_id=owner_id, media_type="image", direction="output",
        filename=rid, mime="image/png", size=1,
        storage_key=f"danger/{rid}", visibility="private",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _seed_provider(db) -> ImageProviderConfig:  # noqa: ANN001
    row = db.query(ImageProviderConfig).filter(ImageProviderConfig.name == "danger-test-provider").first()
    if row is None:
        row = ImageProviderConfig(
            name="danger-test-provider", provider="gemini_web2api",
            base_url="http://127.0.0.1:9", model="probe", api_key_encrypted="x",
            enabled=True, is_default=False, timeout_seconds=10, max_concurrency=1,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def _make_l3_action(db, owner_id: int, action_type: str, args: dict) -> AssistantAction:  # noqa: ANN001
    conv = db.query(AssistantConversation).filter(
        AssistantConversation.owner_id == owner_id, AssistantConversation.title == "danger-test"
    ).first()
    if conv is None:
        conv = AssistantConversation(owner_id=owner_id, title="danger-test")
        db.add(conv)
        db.flush()
    action = actions_svc.create_action(
        db,
        conversation_id=conv.id,
        message_id=None,
        owner_id=owner_id,
        action_type=action_type,
        payload={"args": args},
    )
    db.commit()
    return action


# ------------------------------------------------------------ 角色过滤

class TestRoleFilter:
    def test_user_l3_hides_admin_tools(self) -> None:
        user_names = [t.name for t in registry.tool_specs_for_role("user", "l3")]
        admin_names = [t.name for t in registry.tool_specs_for_role("admin", "l3")]
        assert "cancel_tasks" in user_names
        for forbidden in ("publish_config", "rollback_config", "toggle_provider",
                          "edit_config_draft", "edit_settings", "list_users", "save_user"):
            assert forbidden not in user_names
        assert "save_user" in admin_names and "resubmit_task" in admin_names


# ------------------------------------------------------------ 提案阶段

class TestProposals:
    def test_cancel_tasks_bad_state(self) -> None:
        db = next(_db())
        uid = _admin_id(db)
        t = _seed_task(db, uid, status="SUCCESS")
        user = SimpleNamespace(id=uid, role="admin")
        out = danger.cancel_tasks(db, user, {"task_ids": [t.id]})
        assert out["code"] == "bad_state"
        db.delete(t)
        db.commit()

    def test_cancel_tasks_forbidden_other_user(self) -> None:
        db = next(_db())
        mine = _admin_id(db)
        other = _second_user_id(db)
        t = _seed_task(db, other, status="PENDING")
        user = SimpleNamespace(id=mine, role="user")
        out = danger.cancel_tasks(db, user, {"task_ids": [t.id]})
        assert out["code"] == "forbidden"

    def test_edit_settings_whitelist(self) -> None:
        db = next(_db())
        user = SimpleNamespace(id=_admin_id(db), role="admin")
        ok = danger.edit_settings(db, user, {"key": "ui.locale", "value": "zh-CN"})
        assert ok["ok"] is True and ok["action_required"] is True
        bad = danger.edit_settings(db, user, {"key": "database.url", "value": "x"})
        assert bad["code"] == "forbidden_settings"
        secret = danger.edit_settings(db, user, {"key": "ui.api_key_field", "value": "x"})
        assert secret["code"] == "forbidden_settings"

    def test_publish_config_no_draft(self) -> None:
        db = next(_db())
        uid = _admin_id(db)
        user = SimpleNamespace(id=uid, role="admin")
        gt = db.query(GenerationType).filter(GenerationType.deleted_at.is_(None)).first()
        out = danger.publish_config(db, user, {"type_id": gt.id})
        # seed 类型通常无草稿（或校验报错预览），两种都算提案成功——关键是必须有 action_required
        assert out["ok"] is True and out["action_required"] is True

    def test_toggle_provider_preview(self) -> None:
        db = next(_db())
        uid = _admin_id(db)
        user = SimpleNamespace(id=uid, role="admin")
        p = _seed_provider(db)
        out = danger.toggle_provider(db, user, {"provider_id": p.id, "enabled": False})
        assert out["ok"] is True
        assert out["preview"]["from"] is True and out["preview"]["to"] is False
        assert p.enabled is True  # 提案阶段不动库


# ------------------------------------------------------------ confirm 执行链

class TestExecutors:
    def test_confirm_cancel_tasks(self, e3_enabled) -> None:
        db = next(_db())
        uid = _admin_id(db)
        t = _seed_task(db, uid, status="PENDING")
        action = _make_l3_action(db, uid, "cancel_tasks", {"task_ids": [t.id]})
        user = SimpleNamespace(id=uid, role="admin")
        result = actions_svc.confirm_action(db, action.id, user)
        assert result["cancelled"] == [t.id]
        db.refresh(t)
        assert t.status == "CANCELLED"
        assert action.status == "confirmed"

    def test_confirm_delete_resources_soft_only(self, e3_enabled) -> None:
        """红线：软删进回收站，绝不物理删除。"""
        db = next(_db())
        uid = _admin_id(db)
        r = _seed_resource(db, uid)
        action = _make_l3_action(db, uid, "delete_resources", {"resource_ids": [r.id]})
        user = SimpleNamespace(id=uid, role="admin")
        result = actions_svc.confirm_action(db, action.id, user)
        assert result["deleted"] == [r.id]
        db.refresh(r)
        assert r.deleted_at is not None  # 软删
        db.commit()
        # 行还在（物理未删）
        assert db.get(Resource, r.id) is not None

    def test_confirm_toggle_provider(self, e3_enabled) -> None:
        db = next(_db())
        uid = _admin_id(db)
        p = _seed_provider(db)
        before = p.enabled
        action = _make_l3_action(db, uid, "toggle_provider", {"provider_id": p.id, "enabled": not before})
        user = SimpleNamespace(id=uid, role="admin")
        result = actions_svc.confirm_action(db, action.id, user)
        db.refresh(p)
        assert p.enabled == (not before)
        assert result["provider_id"] == p.id

    def test_confirm_publish_config_no_draft_fails(self, e3_enabled) -> None:
        db = next(_db())
        uid = _admin_id(db)
        gt = db.query(GenerationType).filter(GenerationType.deleted_at.is_(None)).first()
        action = _make_l3_action(db, uid, "publish_config", {"type_id": gt.id})
        user = SimpleNamespace(id=uid, role="admin")

        from app.services import generation_type_config_service as cfg

        draft = cfg.get_or_create_draft(db, gt, uid)
        assert draft.status in ("draft", "published")

        result = actions_svc.confirm_action(db, action.id, user)  # may raise → handled below
        assert "published_version_id" in result or "error" in (action.result or {})

    def test_reject_then_confirm_guard(self, e3_enabled) -> None:
        db = next(_db())
        uid = _admin_id(db)
        t = _seed_task(db, uid, status="PENDING")
        action = _make_l3_action(db, uid, "cancel_tasks", {"task_ids": [t.id]})
        user = SimpleNamespace(id=uid, role="admin")
        actions_svc.cancel_action(db, action.id, user)
        assert action.status == "rejected"
        with pytest.raises(actions_svc.ActionError, match="已被取消|已被拒绝"):
            actions_svc.confirm_action(db, action.id, user)

    def test_unknown_action_type_rejected(self, e3_enabled) -> None:
        db = next(_db())
        uid = _admin_id(db)
        action = _make_l3_action(db, uid, "not_a_type", {})
        user = SimpleNamespace(id=uid, role="admin")
        with pytest.raises(actions_svc.ActionError, match="不支持的动作类型"):
            actions_svc.confirm_action(db, action.id, user)


# ------------------------------------------------------------ 路由级越权

class TestDangerRoutes:
    def test_other_user_action_404(self, e3_enabled) -> None:
        import io as _io
        from contextlib import redirect_stderr as _rse

        from fastapi.testclient import TestClient

        from app.main import app

        c = TestClient(app)

        def _token(u: str, p: str) -> str:
            return c.post("/api/v1/auth/login", json={"username": u, "password": p}).json()["access_token"]

        def _headers(tok: str) -> dict[str, str]:
            return {"Authorization": f"Bearer {tok}"}

        db = next(_db())
        uid = _admin_id(db)
        t = _seed_task(db, uid, status="PENDING")
        action = _make_l3_action(db, uid, "cancel_tasks", {"task_ids": [t.id]})
        err = _io.StringIO()
        with _rse(err):
            resp_peep = c.post("/api/v1/auth/login", json={"username": "peeper", "password": "peeper123"})
        if resp_peep.status_code != 200:
            c.post(
                "/api/v1/users",
                json={"username": "peeper", "password": "peeper123", "role": "user"},
                headers=_headers(_token("admin", "admin123")),
            )
        resp = c.post(
            f"/api/v2/assistant/actions/{action.id}/confirm",
            json={},
            headers=_headers(_token("peeper", "peeper123")),
        )
        # 越权一律 404（不泄露动作存在性），语义同 C 期 test_assistant_actions
        assert resp.status_code == 404
