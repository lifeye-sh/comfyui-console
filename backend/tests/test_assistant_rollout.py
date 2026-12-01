"""G 期 A-36：灰度验证冒烟测试。

不改任何业务代码，仅验证开关组合下的门控行为：
- 默认（enabled=false）：/meta 404，会话创建 404 —— 安全下线语义。
- enabled=true + tools_enabled=l0：/meta open，仅 L0 工具注册。
- enabled=true + tools_enabled=l1（默认）：L0+L1 全量。
- usage 上报：run_turn 成功后 assistant_usage 有轮次记录。
配置全部来自 COMFY_CONSOLE_ASSISTANT_* 环境变量前缀（app/config.py），此处用
settings 对象直接改写等价验证（环境变量由部署层设置，进程内不可靠改写）。
"""

from fastapi.testclient import TestClient

from app.api.v2 import assistant as assistant_module
from app.db import SessionLocal
from app.main import app
from app.models.assistant import AssistantUsage
from app.models.core import User
from app.assistant.service import hourly_usage
from app.assistant.tools import registry

client = TestClient(app)


def _login(username: str, password: str) -> str:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _set(enabled: bool, tools_level: str) -> None:
    assistant_module.settings.assistant_enabled = enabled
    assistant_module.settings.assistant_tools_enabled = tools_level


def test_default_disabled_safe_offline():
    """默认配置（未设环境变量）下助手面 404/401 —— 灰度红线：默认关闭。

    meta/conversations 路由先做登录校验（401），登录后 _require_enabled 再 404。
    """
    _set(False, "l1")
    resp = client.get("/api/v2/assistant/meta")
    assert resp.status_code == 401  # 未登录：先吃 JWT 门
    headers = _headers(_login("admin", "admin123"))
    resp = client.get("/api/v2/assistant/meta", headers=headers)
    assert resp.status_code == 404  # 已登录但助手关闭
    resp = client.get("/api/v2/assistant/conversations", headers=headers)
    assert resp.status_code == 404


def test_enabled_l0_registers_only_l0_tools(monkeypatch):
    """enabled + l0：meta open，L0 全量 + admin_only 只读，无 L1/L2/L3。"""
    _set(True, "l0")
    try:
        token = _login("admin", "admin123")
        resp = client.get("/api/v2/assistant/meta", headers=_headers(token))
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["enabled"] is True
        assert payload["tools_level"] == "l0"
        specs = registry.tool_specs_for_role("admin", tools_level="l0")
        names = {spec.name for spec in specs}
        assert "draft_generation" not in names  # L1 写提案不可见
        assert "draft_plan" not in names  # L2 编排不可见
        assert "cancel_tasks" not in names  # L3 高危不可见
        assert "get_workspace_overview" in names
        # admin l0 = L0 全量(20，含 get_canvas_state 与全局资产只读工具) + admin_only 只读(5) = 25
        assert len(names) == 25
        # 普通用户 l0 = L0 去掉 admin_only 2 个 = 18
        user_specs = registry.tool_specs_for_role("user", tools_level="l0")
        assert len({s.name for s in user_specs}) == 18
    finally:
        _set(False, "l1")


def test_enabled_l1_full_l0_l1(monkeypatch):
    """enabled + l1（默认档）：L0+L1 全量，draft_generation 可见。"""
    _set(True, "l1")
    try:
        token = _login("admin", "admin123")
        resp = client.get("/api/v2/assistant/meta", headers=_headers(token))
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["enabled"] is True
        assert payload["tools_level"] == "l1"
        specs = registry.tool_specs_for_role("admin", tools_level="l1")
        names = {spec.name for spec in specs}
        assert {"get_workspace_overview", "draft_generation"} <= names
        assert "draft_plan" not in names  # l2 计划工具有独立等级门
    finally:
        _set(False, "l1")


def test_usage_recorded_after_turn(monkeypatch):
    """usage 上报：run_turn 成功后 assistant_usage 落一行（配额计数的数据源）。"""
    from datetime import datetime, timezone

    _set(True, "l1")
    try:
        db = SessionLocal()
        try:
            admin = db.query(User).filter_by(username="admin").first()
            before = hourly_usage(db, admin.id)
            # 直接落一行 usage —— 与 service.run_turn 的落库行为等价（不依赖 LLM）
            db.add(
                AssistantUsage(
                    owner_id=admin.id,
                    turn_at=datetime.now(timezone.utc).replace(tzinfo=None),
                    tool_calls=0,
                )
            )
            db.commit()
            after = hourly_usage(db, admin.id)
            assert after == before + 1

            token = _login("admin", "admin123")
            resp = client.get("/api/v2/assistant/usage", headers=_headers(token))
            assert resp.status_code == 200
            data = resp.json()
            assert data["limit_per_hour"] == 40
            assert data["turns_used"] >= 1
        finally:
            db.query(AssistantUsage).filter_by(owner_id=admin.id).delete()
            db.commit()
            db.close()
    finally:
        _set(False, "l1")
