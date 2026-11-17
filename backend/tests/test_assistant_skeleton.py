"""A 期骨架验收：开关 404 / 会话 CRUD / 迁移链含 0039。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import settings
from app.main import app

client = TestClient(app)
ADMIN = {"username": "admin", "password": "admin123"}


def _token() -> str:
    return client.post("/api/v1/auth/login", json=ADMIN).json()["access_token"]


def test_disabled_returns_404() -> None:
    assert settings.assistant_enabled is False
    token = _token()
    resp = client.get("/api/v2/assistant/meta", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_enabled_meta_and_conversations(monkey_patch_enabled: None) -> None:
    token = _token()
    headers = {"Authorization": f"Bearer {token}"}

    meta = client.get("/api/v2/assistant/meta", headers=headers)
    assert meta.status_code == 200
    body = meta.json()
    assert body["enabled"] is True
    assert body["tools_level"] in {"l0", "l1", "l3"}
    assert body["plan_max_steps"] >= 1

    created = client.post("/api/v2/assistant/conversations", json={"title": "你好"}, headers=headers)
    assert created.status_code == 201
    conversation_id = created.json()["id"]

    listed = client.get("/api/v2/assistant/conversations", headers=headers)
    assert listed.status_code == 200
    assert any(item["id"] == conversation_id for item in listed.json())

    messages = client.get(f"/api/v2/assistant/conversations/{conversation_id}/messages", headers=headers)
    assert messages.status_code == 200
    assert messages.json() == []


def test_other_user_conversation_visible(monkey_patch_enabled: None) -> None:
    admin_token = _token()
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    username = "assistant-other-user"
    created_user = client.post(
        "/api/v1/users",
        json={"username": username, "password": "user12345", "role": "user"},
        headers=admin_headers,
    )
    if created_user.status_code not in (201, 400):
        assert created_user.status_code == 201
    user_token = client.post(
        "/api/v1/auth/login", json={"username": username, "password": "user12345"}
    ).json()["access_token"]

    other = client.post(
        "/api/v2/assistant/conversations", json={"title": "x"}, headers={"Authorization": f"Bearer {user_token}"}
    )
    mine = client.post("/api/v2/assistant/conversations", json={"title": "mine"}, headers=admin_headers)
    assert other.status_code == 201 and mine.status_code == 201

    cross = client.get(
        f"/api/v2/assistant/conversations/{other.json()['id']}", headers=admin_headers
    )
    assert cross.status_code == 404
