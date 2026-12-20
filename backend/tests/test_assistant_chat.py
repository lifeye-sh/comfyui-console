"""B 期只读问答验收（docs/v4-ai-assistant-product-plan.md §7 B 行、§8 验收）。

- 系统提示词组装：工具名清单/能力摘要/页面上下文注入；
- registry：16 个 L0 工具注册、role 过滤（普通用户不可见 admin_only）、
  未知工具/越权调用折叠为结构化错误（§5.8 安全表）；
- run_turn：mock LLM 单轮（无工具直答 / 一轮工具后汇总），
  trace 结构、AIGenerationRecord(assistant_chat)、AssistantUsage 落库；
- API：非流式 JSON 应答 + SSE 流事件序列（meta→tool*→token*→done）；
- 越权：用户 A 访问用户 B 会话 404。
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.models import AIProviderConfig

client = TestClient(app)
ADMIN = {"username": "admin", "password": "admin123"}


def _token(username: str = "admin", password: str = "admin123") -> str:
    return client.post("/api/v1/auth/login", json={"username": username, "password": password}).json()["access_token"]


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _ensure_user(username: str, role: str = "user") -> None:
    resp = client.post(
        "/api/v1/users",
        json={"username": username, "password": "user12345", "role": role},
        headers=_headers(_token()),
    )
    assert resp.status_code in (201, 400)


# ------------------------------------------------------- registry / prompts

def test_registry_role_filter() -> None:
    from app.assistant.tools import registry

    admin_names = set(registry.tool_names_for_role("admin"))
    user_names = set(registry.tool_names_for_role("user"))
    assert len(admin_names) >= 14
    assert user_names <= admin_names
    assert {"get_runtime_status", "list_nodes"} <= admin_names
    assert not ({"get_runtime_status", "list_nodes"} & user_names)  # 越权不可见


def test_registry_dispatch_unknown_and_forbidden() -> None:
    from app.assistant.tools import registry

    class FakeUser:
        id = 1
        role = "user"

    unknown = registry.dispatch(None, FakeUser(), "definitely_not_a_tool", {})
    assert unknown["ok"] is False and unknown["code"] == "unknown_tool"

    forbidden = registry.dispatch(None, FakeUser(), "list_nodes", {})
    assert forbidden["ok"] is False and forbidden["code"] == "forbidden"


def test_build_system_prompt_contains_tools() -> None:
    from app.assistant.prompts import build_system_prompt

    text = build_system_prompt(
        "l1",
        ["list_tasks", "get_task"],
        context_page="/v2/tasks",
        capabilities="图片：文生图。",
    )
    assert "list_tasks" in text and "get_task" in text
    assert "/v2/tasks" in text and "文生图" in text
    assert "短剧" in text  # 短剧豁免条款在提示词中


# ------------------------------------------------------------ run_turn

class _FakeMessage:
    def __init__(self, tool_calls: list[dict] | None = None, content: str = "") -> None:
        self.tool_calls = tool_calls or []
        self.content = content


def _patch_chat_call(monkeypatch: pytest.MonkeyPatch, script: list[_FakeMessage]) -> list[dict]:
    """把 service._chat_call 替换为按脚本出牌，并记录每次调用的 messages。"""
    calls: list[dict] = []

    def fake_chat(db, user, provider_config, messages, tools):
        calls.append({"messages": messages, "tools": tools})
        item = script.pop(0) if script else _FakeMessage(content="兜底回答")
        idx = len(calls) - 1
        usage = {"prompt_tokens": 10 + idx, "completion_tokens": 5}
        return _FakeMessage(item.tool_calls, item.content).__dict__ or {}, usage["prompt_tokens"], usage["completion_tokens"]

    monkeypatch.setattr("app.assistant.service._chat_call", fake_chat)
    return calls


class _FakeProvider:
    """字段对齐 AIProviderConfig；测试内用真实行避免 FK 约束。"""
    id = None  # type: ignore[assignment]
    model = "fake-model"
    max_tokens = 256
    timeout_seconds = 5
    base_url = "http://example.invalid/v1"
    api_key_encrypted = "x"  # 不触发真实网络调用：_chat_call 已被替换


@pytest.fixture
def fake_provider(monkeypatch: pytest.MonkeyPatch) -> AIProviderConfig:
    """插入/复用一条启用状态的供应商配置行（满足 FK），让测试不依赖网络。"""
    from app.db import SessionLocal
    from app.models import AIProviderConfig

    with SessionLocal() as db:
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
            db.refresh(row)
        import app.assistant.service as service

        captured_row = row
        monkeypatch.setattr(service, "provider", lambda db_, provider_id: captured_row)
        return row


def test_run_turn_direct_answer(
    monkey_patch_enabled: None,
    fake_provider: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.assistant.service as service
    from app.db import SessionLocal
    from app.models import AIGenerationRecord, AssistantConversation

    calls = _patch_chat_call(monkeypatch, [_FakeMessage(content="今天没有进行中的任务。")])
    with SessionLocal() as db:
        user = _get_user(db, "admin")
        conv = AssistantConversation(owner_id=user.id, title="直答")
        db.add(conv)
        db.commit()

        message, trace = service.run_turn(db, user, conv, "现在有任务在跑吗")
        db.commit()

        assert message.role == "assistant"
        assert message.content == "今天没有进行中的任务。"
        assert trace == []
        record = (
            db.query(AIGenerationRecord)
            .filter(AIGenerationRecord.operation == "assistant_chat")
            .order_by(AIGenerationRecord.id.desc())
            .first()
        )
        assert record is not None and record.model == "fake-model"
        assert record.total_tokens == record.input_tokens + record.output_tokens


def test_run_turn_with_tool_round(
    monkey_patch_enabled: None,
    fake_provider: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.assistant.service as service
    from app.db import SessionLocal
    from app.models import AssistantConversation, AssistantUsage

    tool_call = [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "list_tasks", "arguments": json.dumps({"status": "active"})},
        }
    ]
    _patch_chat_call(
        monkeypatch,
        [
            _FakeMessage(tool_calls=tool_call),
            _FakeMessage(content="你有 2 个进行中的任务：#401、#402。"),
        ],
    )
    with SessionLocal() as db:
        user = _get_user(db, "admin")
        conv = AssistantConversation(owner_id=user.id, title="有工具")
        db.add(conv)
        db.commit()

        message, trace = service.run_turn(db, user, conv, "看看我的任务")
        db.commit()

        assert len(trace) == 1
        assert trace[0]["name"] == "list_tasks"
        assert trace[0]["status"] in {"ok", "error"}  # 空库可能查询成功无数据
        assert message.content.startswith("你有 2 个进行中的任务")
        usage = db.query(AssistantUsage).filter(AssistantUsage.conversation_id == conv.id).first()
        assert usage is not None and usage.tool_calls == 1


# ------------------------------------------------------------- API 层

def _get_user(db: Any, username: str) -> Any:
    from app.models import User

    return db.query(User).filter(User.username == username).first()


def _create_conversation(token: str) -> int:
    resp = client.post(
        "/api/v2/assistant/conversations",
        json={"title": "验收"},
        headers=_headers(token),
    )
    assert resp.status_code == 201
    return resp.json()["id"]


def test_message_turn_non_stream_json(
    monkey_patch_enabled: None,
    fake_provider: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.assistant.service as service

    _patch_chat_call(monkeypatch, [_FakeMessage(content="回答：素材库共 0 张图。")])
    token = _token()
    conversation_id = _create_conversation(token)
    resp = client.post(
        f"/api/v2/assistant/conversations/{conversation_id}/messages",
        json={"content": "素材库有几张图", "stream": False},
        headers=_headers(token),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["message"]["role"] == "assistant"
    assert "素材库" in body["message"]["content"]
    assert body["trace"] == []

    # 消息列表应有 user + assistant 两条
    listed = client.get(
        f"/api/v2/assistant/conversations/{conversation_id}/messages",
        headers=_headers(token),
    )
    assert [m["role"] for m in listed.json()] == ["user", "assistant"]


def test_message_turn_sse_stream(
    monkey_patch_enabled: None,
    fake_provider: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.assistant.service as service

    tool_call = [
        {
            "id": "call_2",
            "type": "function",
            "function": {"name": "get_workspace_overview", "arguments": "{}"},
        }
    ]
    _patch_chat_call(
        monkeypatch,
        [_FakeMessage(tool_calls=tool_call), _FakeMessage(content="概览：全部正常。")],
    )
    token = _token()
    conversation_id = _create_conversation(token)
    resp = client.post(
        f"/api/v2/assistant/conversations/{conversation_id}/messages",
        json={"content": "给我个总览"},
        headers={**_headers(token), "Accept": "text/event-stream"},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    events: list[tuple[str, dict]] = []
    for block in resp.text.split("\n\n"):
        lines = block.strip().splitlines()
        if not lines:
            continue
        event = lines[0].removeprefix("event: ")
        data = json.loads(lines[1].removeprefix("data: "))
        events.append((event, data))

    names = [e for e, _ in events]
    assert names[0] == "meta"
    assert "tool" in names
    assert "token" in names
    assert names[-1] == "done"
    done = events[-1][1]
    assert done["finish_reason"] == "stop"
    assert "概览" in done["payload"]["message"]["content"]


def test_message_turn_other_user_403(monkey_patch_enabled: None, fake_provider: None) -> None:
    _ensure_user("assistant-b-user")
    admin_token = _token()
    conversation_id = _create_conversation(admin_token)

    other_token = _token("assistant-b-user", "user12345")
    resp = client.post(
        f"/api/v2/assistant/conversations/{conversation_id}/messages",
        json={"content": "hi", "stream": False},
        headers=_headers(other_token),
    )
    assert resp.status_code == 404  # 会话不存在（不泄露他人会话存在性）


def test_disabled_message_turn_404() -> None:
    token = _token()
    resp = client.post(
        "/api/v2/assistant/conversations/1/messages",
        json={"content": "hi", "stream": False},
        headers=_headers(token),
    )
    assert resp.status_code == 404


@pytest.mark.parametrize("source", ["attached", "selected"])
def test_iris_writes_from_image_without_generation(monkey_patch_enabled, fake_provider, monkeypatch, source):
    from app.assistant import service
    from app.db import SessionLocal
    from app.models import AssistantConversation, Resource, AssistantAction, Task
    text = "根据图片设计15秒的女人讲述心灵鸡汤的视频提示词"
    calls = _patch_chat_call(monkeypatch, [_FakeMessage(content="0–15秒，人物面对镜头说话。")])
    monkeypatch.setattr(service, "sample_frames", lambda image: ["data:image/jpeg;base64,example"])
    with SessionLocal() as db:
        user = _get_user(db, "admin")
        conv = AssistantConversation(owner_id=user.id, title="看图写词")
        picture = Resource(owner_id=user.id, media_type="image", filename="reference.png",
                           storage_key="mock/reference.png", size=1)
        db.add_all([picture, conv])
        db.flush()
        before = db.query(Task).count()
        context = {"canvas":{"selected_nodes":[{"resource_id":picture.id}]}}
        events = list(service.run_turn_stream(db, user, conv, text, workspace_context=context if source == "selected" else {},
                                             attachments=[picture.id] if source == "attached" else []))
        assert len(calls) == 1 and not calls[0]["tools"]
        request = calls[0]["messages"][-1]["content"]
        assert request[0]["text"] == text and request[1]["image_url"]["url"].startswith("data:image/jpeg")
        assert {event for event,_ in events} == {"token","done"}
        row, trace = events[-1][1]
        assert not trace and row.meta_json["record_id"] and conv.last_message_at
        assert db.query(Task).count() == before and not db.query(AssistantAction).filter_by(conversation_id=conv.id).count()
        assert "base64" not in str(row.meta_json)
        with pytest.raises(service.AssistantConfigurationError):
            service._writing_messages(db, -1, text, {}, [picture.id])
        missing, trace = service.run_turn(db, user, conv, text)
        assert "参考图" in missing.content and not trace and len(calls) == 1


def test_iris_prompt_intent_and_errors():
    from app.assistant.service import _writing_request, _summarize_result, _budget_result
    assert _writing_request("根据图片设计15秒的女人讲述心灵鸡汤的视频提示词")
    assert _writing_request("润色当前选中节点的提示词")
    assert not _writing_request("用上面的提示词生成视频")
    assert not _writing_request("帮我搜索提示词库")
    assert not _writing_request("把提示词填入选中的节点")
    result = {"ok":False, "missing":["请提供图片"]}
    assert "请提供图片" in _summarize_result(result)
    assert _budget_result(result)["missing"] == result["missing"]


def test_iris_repeated_failure_stops_tools(monkey_patch_enabled, fake_provider, monkeypatch):
    from app.assistant import service
    from app.db import SessionLocal
    from app.models import AssistantConversation
    bad_call = [{"id":"x","function":{"name":"get_generation_capability","arguments":'{"code":"missing_probe"}'}}]
    calls = _patch_chat_call(monkeypatch, [_FakeMessage(tool_calls=bad_call), _FakeMessage(tool_calls=bad_call),
                                          _FakeMessage(content="未找到该类型。")])
    with SessionLocal() as db:
        user = _get_user(db, "admin")
        conv = AssistantConversation(owner_id=user.id, title="重复错误")
        db.add(conv)
        db.flush()
        reply, trace = service.run_turn(db, user, conv, "查询生成能力")
        assert reply.content == "未找到该类型。"
        assert not calls[-1]["tools"] and trace[-1]["code"] == "repeated_failure"
