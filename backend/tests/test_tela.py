from types import SimpleNamespace
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v2 import tela
from app.core.deps import get_current_user
from app.db import SessionLocal
from app.models.ai import TelaConnection

URL = "http://192.168.1.20:17890/mcp"


@pytest.fixture
def app():
    app = FastAPI()
    app.include_router(tela.router)
    return app


def test_permissions(app):
    client = TestClient(app)
    assert client.get("/tela").status_code in (401, 403)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role="user")
    assert client.get("/tela").status_code == 403
    assert client.post("/tela/1/test").status_code == 403


def test_connections(app, monkeypatch):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role="admin")
    client = TestClient(app)
    body = {"name": "Studio", "endpoint": URL}
    assert client.post("/tela", json=body).status_code == 422
    for bad in ("http://user:pass@studio/mcp", URL + "?token=bad", "file:///mcp"):
        assert client.post("/tela", json=dict(body, endpoint=bad, token="demo")).status_code == 422
    data = dict(body, token="first-secret")
    created = client.post("/tela", json=data)
    assert created.status_code == 201
    key = created.json()["id"]
    path = f"/tela/{key}"
    assert created.json() == dict(body, id=key, enabled=True)
    assert client.get("/tela").json() == [created.json()]
    assert client.post("/tela", json=data).status_code == 409
    assert client.put(path, json=dict(body, endpoint="https://second/mcp")).status_code == 422
    assert client.put(path, json=dict(body, enabled=False, token="")).json()["enabled"] is False
    with SessionLocal() as db:
        stored = db.get(TelaConnection, key).token_encrypted
        assert stored != data["token"] and tela.decrypt_api_key(stored) == data["token"]
    assert client.put(path, json=dict(body, token="second-secret")).status_code == 200

    def remote(self, request):
        assert request.headers["authorization"] == "Bearer second-secret"
        assert str(request.url) == URL
        assert json.loads(request.content)["params"]["name"] == "get_capabilities"
        caps = {"studio_version": "0.4.12", "ready_for_image": True, "token": "hidden"}
        return httpx.Response(200, json={
            "result": {"content": [{"type": "text", "text": json.dumps(caps)}]}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", remote)
    result = client.post(path + "/test")
    assert result.json() == {"version": "0.4.12", "gpu": "未识别显卡", "ready": ["图片"]}
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *a, **kw: httpx.Response(401, text="second-secret"))
    failure = client.post(path + "/test")
    assert failure.status_code == 422 and "second-secret" not in failure.text
    assert client.delete(path).status_code == 200
    assert client.get("/tela").json() == []
