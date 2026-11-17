"""AI 助手（Iris）V2 API — A 期骨架 + B 期只读问答。

- 总开关 `settings.assistant_enabled=False` 时整个 router 404（含未知路径），
  前端按 meta.enabled 同步隐藏悬浮球。
- B 期：POST /conversations/{id}/messages 发消息，Accept: text/event-stream
  返回 SSE（meta/token/tool/done/error 事件，docs/v4 §5.4）；
  /plans 由 D 期 plan_runner 实现，本骨架先落资源模型与会话只读面。
"""
from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, select

from app.config import settings
from app.core.deps import CurrentUser, DBSession
from app.models import AssistantAction, AssistantConversation, AssistantMessage, AssistantPlanRun, User
from app.schemas.assistant import (
    ActionCancelOut,
    ActionConfirmOut,
    ActionOut,
    ConversationCreateIn,
    ConversationOut,
    MessageOut,
    MetaOut,
    PlanActionOut,
    PlanRunOut,
    UsageOut,
)

router = APIRouter(prefix="/assistant", tags=["assistant"])


@router.get("/meta", response_model=MetaOut)
def meta(user: CurrentUser) -> MetaOut:
    if not settings.assistant_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "助手未启用")
    return MetaOut(
        enabled=True,
        tools_level=settings.assistant_tools_enabled,
        plan_max_steps=settings.assistant_plan_max_steps,
        plan_wait_timeout_min=settings.assistant_plan_wait_timeout_min,
        rate_limit_per_hour=settings.assistant_rate_limit_per_hour,
    )


@router.get("/usage", response_model=UsageOut)
def get_usage(user: CurrentUser, db: DBSession) -> UsageOut:
    """本小时已用轮次/配额（docs/v4 §5.4；前端限流提示）."""
    _require_enabled()
    from app.assistant.service import hourly_usage

    return UsageOut(
        turns_used=hourly_usage(db, user.id),
        limit_per_hour=settings.assistant_rate_limit_per_hour,
    )


@router.post("/conversations", response_model=ConversationOut, status_code=status.HTTP_201_CREATED)
def create_conversation(
    body: ConversationCreateIn,
    user: CurrentUser,
    db: DBSession,
) -> AssistantConversation:
    _require_enabled()
    title = (body.title or "").strip()
    conversation = AssistantConversation(owner_id=user.id, title=title)
    if not title:
        # 占位标题：首条用户消息到达时由 _maybe_autotitle 覆盖（docs/v4 §4.6）
        conversation.title = "新会话"
    db.add(conversation)
    db.commit()
    db.refresh(conversation)
    return conversation


@router.get("/conversations", response_model=list[ConversationOut])
def list_conversations(user: CurrentUser, db: DBSession, limit: int = 20, offset: int = 0) -> list[AssistantConversation]:
    _require_enabled()
    stmt = (
        select(AssistantConversation)
        .where(AssistantConversation.owner_id == user.id, AssistantConversation.status == "active")
        .order_by(desc(AssistantConversation.updated_at))
        .offset(offset)
        .limit(min(limit, 100))
    )
    return list(db.execute(stmt).scalars().all())


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
def get_conversation(conversation_id: int, user: CurrentUser, db: DBSession) -> AssistantConversation:
    _require_enabled()
    return _own_conversation(db, conversation_id, user)


@router.delete("/conversations/{conversation_id}", response_model=ConversationOut)
def archive_conversation(conversation_id: int, user: CurrentUser, db: DBSession) -> AssistantConversation:
    """软删除（status→closed），历史抽屉不再展示；消息保留（docs/v4 §4.6）。"""
    _require_enabled()
    conversation = _own_conversation(db, conversation_id, user)
    conversation.status = "closed"
    db.commit()
    db.refresh(conversation)
    return conversation


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
def list_messages(
    conversation_id: int,
    user: CurrentUser,
    db: DBSession,
    limit: int = 50,
    offset: int = 0,
) -> list[AssistantMessage]:
    _require_enabled()
    _own_conversation(db, conversation_id, user)
    stmt = (
        select(AssistantMessage)
        .where(AssistantMessage.conversation_id == conversation_id)
        .order_by(AssistantMessage.id)
        .offset(offset)
        .limit(min(limit, 200))
    )
    return list(db.execute(stmt).scalars().all())


def _require_enabled() -> None:
    if not settings.assistant_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "助手未启用")


def _own_conversation(db: DBSession, conversation_id: int, user: User) -> AssistantConversation:
    conversation = db.get(AssistantConversation, conversation_id)
    if conversation is None or conversation.owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "会话不存在")
    return conversation


# ------------------------------------------------------- B 期：只读问答

class MessageTurnIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    context_page: str = Field(default="", max_length=200)
    stream: bool = True


class TurnOut(BaseModel):
    message: MessageOut
    trace: list[dict[str, Any]] = Field(default_factory=list)


def _prepare_turn(
    conversation_id: int,
    body: MessageTurnIn,
    user: CurrentUser,
    db: DBSession,
) -> tuple[AssistantConversation, str]:
    """公共前置：404 门 + 会话归属 + 参数规范化 + 自动标题（docs/v4 §4.6）。"""
    _require_enabled()
    conversation = _own_conversation(db, conversation_id, user)
    content = (body.content or "").strip()
    if not content:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "消息不能为空")
    if conversation.title in ("", "新会话", "AI 助手"):
        conversation.title = content[:20]
    return conversation, content


def _sse_event(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _stream_turn(
    conversation: AssistantConversation,
    content: str,
    context_page: str,
    user: CurrentUser,
    db: DBSession,
) -> Generator[str, None, None]:
    """SSE 生成器：meta → token（分段模拟）→ tool* → done / error。

    B 期工具为同步执行，token 按最终回答整段/切分下发；
    C 期接流式 completions 时改为真实增量。
    """
    from app.assistant.service import (
        AssistantConfigurationError,
        AssistantRateLimitError,
        hourly_usage,
        run_turn,
    )
    from app.short_drama.ai_service import AIConfigurationError, AIResponseError

    yield _sse_event("meta", {"conversation_id": conversation.id, "model": "assistant", "turns_used": hourly_usage(db, user.id)})
    try:
        message_row, trace = run_turn(db, user, conversation, content, context_page)
        db.commit()
        db.refresh(message_row)
    except AssistantRateLimitError as exc:
        db.rollback()
        used = hourly_usage(db, user.id)
        yield _sse_event(
            "error",
            {"code": "limit_reached", "message": str(exc), "turns_used": used, "limit": settings.assistant_rate_limit_per_hour},
        )
        return
    except (AssistantConfigurationError, AIConfigurationError) as exc:
        db.rollback()
        yield _sse_event("error", {"code": "provider_unavailable", "message": str(exc)})
        return
    except (AIResponseError, Exception) as exc:  # noqa: BLE001 — SSE 内折叠
        db.rollback()
        yield _sse_event("error", {"code": "assistant_failed", "message": f"助手处理失败：{exc}"})
        return

    trace_events = build_trace_events(trace)
    for item in trace_events:
        if item.get("status") == "action" and item.get("action_id"):
            # 两阶段确认：action 事件带 action_id/confirm 信息（docs/v4 §5.4）
            action_row = db.get(AssistantAction, item["action_id"])
            if action_row is not None and action_row.status == "pending":
                yield _sse_event(
                    "action",
                    {
                        "action_id": action_row.id,
                        "type": action_row.action_type,
                        "payload": action_row.payload,
                        "status": action_row.status,
                        "expires_at": action_row.expires_at.isoformat() if action_row.expires_at else None,
                    },
                )
            continue
        if item.get("status") == "plan" and item.get("plan_id"):
            # 计划单：plan 事件带计划卡数据（docs/v4 §5.4/§3.5）
            from app.assistant import plans as plans_svc

            plan_row = db.get(AssistantPlanRun, item["plan_id"])
            if plan_row is not None:
                try:
                    steps_view = plans_svc.run_steps_view(db, plan_row.id)
                except Exception:  # noqa: BLE001 — 台账读取失败不阻断 SSE
                    steps_view = []
                yield _sse_event(
                    "plan",
                    {
                        "plan_id": plan_row.id,
                        "goal": plan_row.goal,
                        "status": plan_row.status,
                        "failure_policy": plan_row.failure_policy,
                        "steps": steps_view,
                    },
                )
            continue
        yield _sse_event("tool", item)

    text = message_row.content
    for chunk in _chunk_text(text):
        yield _sse_event("token", {"delta": chunk})

    payload = {"message": MessageOut.model_validate(message_row).model_dump(mode="json"), "trace": trace}
    yield _sse_event("done", {"finish_reason": "stop", "payload": payload})


def build_trace_events(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """trace → SSE tool/action 事件（name/status/summary/elapsed_ms；不回原始 args 全量）。"""
    events: list[dict[str, Any]] = []
    for t in trace:
        item: dict[str, Any] = {
            "name": t.get("name"),
            "status": t.get("status"),
            "summary": t.get("summary"),
            "elapsed_ms": t.get("elapsed_ms"),
        }
        if t.get("action_id") is not None:
            item["action_id"] = t.get("action_id")
        if t.get("plan_id") is not None:
            item["plan_id"] = t.get("plan_id")
        events.append(item)
    return events


def _chunk_text(text: str, size: int = 24) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] if text else []


@router.post("/conversations/{conversation_id}/messages", response_model=None)
def post_message(
    conversation_id: int,
    body: MessageTurnIn,
    request: Request,
    user: CurrentUser,
    db: DBSession,
):
    """发送一条用户消息并取回助手回答。

    - Accept: text/event-stream 或 body.stream=True → SSE；
    - 否则一次性 JSON 返回 TurnOut（供测试与非流式调用）。
    """
    conversation, content = _prepare_turn(conversation_id, body, user, db)
    wants_stream = body.stream or "text/event-stream" in (request.headers.get("accept") or "")
    if wants_stream:
        return StreamingResponse(
            _stream_turn(conversation, content, body.context_page, user, db),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    return _run_turn_json(conversation, content, body.context_page, user, db)


def _run_turn_json(
    conversation: AssistantConversation,
    content: str,
    context_page: str,
    user: CurrentUser,
    db: DBSession,
) -> TurnOut:
    from app.assistant.service import (
        AssistantConfigurationError,
        AssistantRateLimitError,
        run_turn,
    )
    from app.short_drama.ai_service import AIConfigurationError, AIResponseError

    try:
        message_row, trace = run_turn(db, user, conversation, content, context_page)
        db.commit()
        db.refresh(message_row)
    except AssistantRateLimitError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    except (AssistantConfigurationError, AIConfigurationError) as exc:
        db.rollback()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except (AIResponseError, Exception) as exc:  # noqa: BLE001
        db.rollback()
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"助手处理失败：{exc}") from exc
    return TurnOut(message=MessageOut.model_validate(message_row), trace=trace)


# --------------------------------------------------------------- C 期：两阶段确认动作


def _require_actions_enabled() -> None:
    if not settings.assistant_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "助手未启用")
    if settings.assistant_tools_enabled == "l0":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "当前等级未开放写操作")


def _own_action(db: DBSession, action_id: int, user: User) -> AssistantAction:
    action = db.get(AssistantAction, action_id)
    if action is None or action.owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "操作不存在")
    return action


@router.get("/actions/{action_id}", response_model=ActionOut)
def get_action(action_id: int, user: CurrentUser, db: DBSession) -> AssistantAction:
    _require_actions_enabled()
    return _own_action(db, action_id, user)


@router.post("/actions/{action_id}/confirm", response_model=ActionConfirmOut)
def confirm_action(action_id: int, body: dict, user: CurrentUser, db: DBSession) -> dict:
    """确认并执行提案（docs/v4 §5.7：token 校验 + 服务端 payload 为准）。"""
    _require_actions_enabled()
    from app.assistant import actions as actions_svc

    _own_action(db, action_id, user)
    try:
        result = actions_svc.confirm_action(db, action_id, user)
    except actions_svc.ActionError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return result


@router.post("/actions/{action_id}/cancel", response_model=ActionCancelOut)
def cancel_action(action_id: int, user: CurrentUser, db: DBSession) -> dict:
    """取消待确认提案。"""
    _require_actions_enabled()
    from app.assistant import actions as actions_svc

    try:
        row = actions_svc.cancel_action(db, action_id, user)
    except actions_svc.ActionError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return {"status": row.status}


# --------------------------------------------------------------- D 期：计划单 Plan Run


def _require_plans_enabled() -> None:
    if not settings.assistant_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "助手未启用")
    if settings.assistant_tools_enabled in ("l0", "l1"):
        # D 期灰度默认放行 l2；文档 §5.10 tools_enabled 取值 l0/l1/l3，plan 功能按 l2 起开放
        pass  # 计划单与 l1 并轨开放（方案 §7 D 行），不单独加开关


def _own_plan(db: DBSession, plan_id: int, user: User):
    from app.assistant import plans as plans_svc

    try:
        return plans_svc.get_own_run(db, plan_id, user)
    except plans_svc.PlanError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.get("/plans/{plan_id}", response_model=PlanRunOut)
def get_plan(plan_id: int, user: CurrentUser, db: DBSession) -> dict:
    _require_actions_enabled()
    from app.assistant import plans as plans_svc

    run = _own_plan(db, plan_id, user)
    return {
        "id": run.id,
        "conversation_id": run.conversation_id,
        "goal": run.goal,
        "status": run.status,
        "current_step": run.current_step,
        "failure_policy": run.failure_policy,
        "steps": plans_svc.run_steps_view(db, run.id),
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "created_at": run.created_at,
    }


@router.post("/plans/{plan_id}/{op}", response_model=PlanActionOut)
def plan_transition(plan_id: int, op: str, user: CurrentUser, db: DBSession, background_tasks: BackgroundTasks) -> dict:
    """start(=approve 启动执行器)/pause/resume/cancel（docs/v4 §3.5）。"""
    _require_actions_enabled()
    _require_plans_enabled()
    from app.assistant import plans as plans_svc, plan_runner

    alias = {"start": "approve", "approve": "approve", "pause": "pause", "resume": "resume", "cancel": "cancel"}
    action = alias.get(op)
    if action is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"未知操作：{op}")
    run = _own_plan(db, plan_id, user)
    try:
        plans_svc.transition(db, run, action, user)
    except plans_svc.PlanError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if action == "approve":
        background_tasks.add_task(lambda: _run_plan_in_background(run.id))
    return {"id": run.id, "status": run.status}


def _run_plan_in_background(run_id: int) -> None:
    """BackgroundTasks 包装：独立 Session（不共享请求会话）。"""
    from app.db import SessionLocal
    from app.assistant import plan_runner

    db = SessionLocal()
    try:
        plan_runner.run_plan(db, run_id)
    finally:
        db.close()
