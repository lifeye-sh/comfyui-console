"""F 期体验打磨测试：限流落表 + 会话管理（自动标题/归档）goal-ccbb1912。

- 限流：run_turn 入口 _check_rate_limit（assistant_usage 滚动 1 小时窗口），
  重启不丢（数据落表）；SSE/JSON 两条路径 429/limit_reached 事件；GET /usage。
- 会话：DELETE 归档（closed 后列表不可见）、自动标题（首条消息前 20 字）。
复用 test_assistant_chat 的 fake provider / fake _chat_call 套路。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.db import SessionLocal
from app.models import AIProviderConfig, AssistantConversation, AssistantUsage, User

client = TestClient(app)


def _token(username: str = "admin", password: str = "admin123") -> str:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def enabled(monkeypatch: pytest.MonkeyPatch):
    from app.config import settings

    monkeypatch.setattr(settings, "assistant_enabled", True)
    yield


@pytest.fixture()
def fake_provider(_db_rows=None):
    """默认文本供应商（FK 需要），幂等 get-or-create（字段与 chat 测试对齐）。"""
    db = SessionLocal()
    try:
        row = db.query(AIProviderConfig).filter(AIProviderConfig.name == "fake-provider").first()
        if row is None:
            row = AIProviderConfig(
                name="fake-provider",
                provider="openai_compatible",
                base_url="http://example.invalid/v1",
                model="fake-model",
                api_key_encrypted="x",
                enabled=True,
                is_default=True,
                timeout_seconds=5,
                max_tokens=256,
            )
            db.add(row)
            db.commit()
        return row.id
    finally:
        db.close()


def _patch_chat_call(monkeypatch: pytest.MonkeyPatch, reply: str = "好的。") -> None:
    import app.assistant.service as service

    # service 约定 _chat_call 返回 (httpx json message dict, pt, ct)，
    # 循环用 message.get("tool_calls"/"content") 读。
    def _fake(db, user, provider_config, messages, tools):
        return ({"tool_calls": [], "content": reply}, 10, 5)

    monkeypatch.setattr(service, "_chat_call", _fake)


# ------------------------------------------------------------- 限流


def _clear_usage() -> None:
    """清空本文件测试造成的 usage 计数，避免用例间通过 assistant_usage 互相污染。"""
    db = SessionLocal()
    try:
        db.query(AssistantUsage).delete()
        db.commit()
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _fresh_usage():
    _clear_usage()
    yield
    _clear_usage()


def _seed_usage(user_id: int, count: int, minutes_ago: int = 0) -> None:
    db = SessionLocal()
    try:
        base = datetime.utcnow() - timedelta(minutes=minutes_ago)
        for i in range(count):
            db.add(
                AssistantUsage(
                    owner_id=user_id,
                    turn_at=base - timedelta(seconds=i),
                )
            )
        db.commit()
    finally:
        db.close()


def _admin_id() -> int:
    db = SessionLocal()
    try:
        return db.query(User).filter(User.username == "admin").first().id
    finally:
        db.close()


def test_rate_limit_blocks_41st_turn(enabled, fake_provider, monkeypatch: pytest.MonkeyPatch):
    from app.config import settings

    monkeypatch.setattr(settings, "assistant_rate_limit_per_hour", 3)
    _seed_usage(_admin_id(), 3)  # 最近 1 小时内已有 3 轮
    token = _token()
    conv = client.post(
        "/api/v2/assistant/conversations", json={"title": "限流"}, headers=_headers(token)
    ).json()

    # SSE 路径：limit_reached 事件，无 done
    resp = client.post(
        f"/api/v2/assistant/conversations/{conv['id']}/messages",
        json={"content": "hi"},
        headers=_headers(token),
    )
    assert resp.status_code == 200
    assert "event: error" in resp.text
    assert '"limit_reached"' in resp.text
    assert "event: done" not in resp.text

    # JSON 路径：429
    resp2 = client.post(
        f"/api/v2/assistant/conversations/{conv['id']}/messages",
        json={"content": "hi", "stream": False},
        headers=_headers(token),
    )
    assert resp2.status_code == 429


def test_rate_limit_window_expires(enabled, fake_provider, monkeypatch: pytest.MonkeyPatch):
    """窗口外的旧轮次不计入——滑动 1 小时语义。"""
    from app.config import settings

    monkeypatch.setattr(settings, "assistant_rate_limit_per_hour", 3)
    _seed_usage(_admin_id(), 3, minutes_ago=61)
    token = _token()
    conv = client.post(
        "/api/v2/assistant/conversations", json={"title": "过窗"}, headers=_headers(token)
    ).json()
    _patch_chat_call(monkeypatch)
    resp = client.post(
        f"/api/v2/assistant/conversations/{conv['id']}/messages",
        json={"content": "hi", "stream": False},
        headers=_headers(token),
    )
    assert resp.status_code == 200, resp.text


def test_get_usage_reports_counts(enabled, fake_provider):
    used = 5
    _seed_usage(_admin_id(), used)
    token = _token()
    resp = client.get("/api/v2/assistant/usage", headers=_headers(token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["turns_used"] >= used
    assert body["limit_per_hour"] >= 1
    assert body["window"] == "rolling_1h"


def test_limit_persists_across_sessions(enabled, fake_provider, monkeypatch: pytest.MonkeyPatch):
    """配额落表：换一个 service 层新 session 查，计数仍在（重启不丢语义）。"""
    from app.config import settings

    monkeypatch.setattr(settings, "assistant_rate_limit_per_hour", 40)
    _seed_usage(_admin_id(), 2)
    from app.assistant.service import hourly_usage

    db = SessionLocal()
    try:
        assert hourly_usage(db, _admin_id()) >= 2
    finally:
        db.close()


# ------------------------------------------------------------- 会话管理


def test_autotitle_on_first_message(enabled, fake_provider, monkeypatch: pytest.MonkeyPatch):
    _patch_chat_call(monkeypatch)
    token = _token()
    conv = client.post(
        "/api/v2/assistant/conversations", json={"title": ""}, headers=_headers(token)
    ).json()
    assert conv["title"] == "新会话"
    resp = client.post(
        f"/api/v2/assistant/conversations/{conv['id']}/messages",
        json={"content": "帮我把昨天的封面图反推成提示词", "stream": False},
        headers=_headers(token),
    )
    assert resp.status_code == 200, resp.text
    fresh = client.get(
        f"/api/v2/assistant/conversations/{conv['id']}", headers=_headers(token)
    ).json()
    assert fresh["title"].strip() == "帮我把昨天的封面图反推成提示词"[:20]


def test_autotitle_skips_named_conversation(enabled, fake_provider, monkeypatch: pytest.MonkeyPatch):
    _patch_chat_call(monkeypatch)
    token = _token()
    conv = client.post(
        "/api/v2/assistant/conversations", json={"title": "我起的名字"}, headers=_headers(token)
    ).json()
    client.post(
        f"/api/v2/assistant/conversations/{conv['id']}/messages",
        json={"content": "换个话题聊聊", "stream": False},
        headers=_headers(token),
    )
    fresh = client.get(
        f"/api/v2/assistant/conversations/{conv['id']}", headers=_headers(token)
    ).json()
    assert fresh["title"] == "我起的名字"


def test_archive_hides_from_list(enabled):
    token = _token()
    conv = client.post(
        "/api/v2/assistant/conversations", json={"title": "要归档"}, headers=_headers(token)
    ).json()
    resp = client.delete(
        f"/api/v2/assistant/conversations/{conv['id']}", headers=_headers(token)
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "closed"
    listing = client.get("/api/v2/assistant/conversations", headers=_headers(token)).json()
    assert all(c["id"] != conv["id"] for c in listing)
    # 单条仍可读（归档语义），消息不丢
    single = client.get(
        f"/api/v2/assistant/conversations/{conv['id']}", headers=_headers(token)
    )
    assert single.status_code == 200


def test_archive_other_user_404(enabled):
    admin_token = _token()
    conv = client.post(
        "/api/v2/assistant/conversations", json={"title": "admin 的"},
        headers=_headers(admin_token),
    ).json()
    # 造一个第二用户（登录失败则先由 admin 创建，同 danger 测试套路）
    peeper_pw = "peeper123"
    if client.post("/api/v1/auth/login", json={"username": "peeper", "password": peeper_pw}).status_code != 200:
        client.post(
            "/api/v1/users",
            json={"username": "peeper", "password": peeper_pw, "role": "user"},
            headers=_headers(admin_token),
        )
    peeper_token = _token("peeper", peeper_pw)
    resp = client.delete(
        f"/api/v2/assistant/conversations/{conv['id']}", headers=_headers(peeper_token)
    )
    assert resp.status_code == 404
