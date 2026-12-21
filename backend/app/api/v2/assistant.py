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
from concurrent.futures import ThreadPoolExecutor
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
_SSE_EXECUTOR = ThreadPoolExecutor(max_workers=16, thread_name_prefix="assistant-sse")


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
) -> list[MessageOut]:
    _require_enabled()
    _own_conversation(db, conversation_id, user)
    stmt = (
        select(AssistantMessage)
        .where(AssistantMessage.conversation_id == conversation_id)
        .order_by(AssistantMessage.id)
        .offset(offset)
        .limit(min(limit, 200))
    )
    rows = list(db.execute(stmt).scalars().all())
    action_ids: set[int] = set()
    plan_ids: set[int] = set()
    for r in rows:
        if r.role != "assistant" or not isinstance(r.meta_json, dict):
            continue
        for t in r.meta_json.get("trace") or []:
            if not isinstance(t, dict):
                continue
            if t.get("action_id"):
                action_ids.add(int(t["action_id"]))
            if t.get("plan_id"):
                plan_ids.add(int(t["plan_id"]))

    actions_map = (
        {a.id: a for a in db.query(AssistantAction).filter(AssistantAction.id.in_(action_ids)).all()}
        if action_ids
        else {}
    )
    plans_map = (
        {p.id: p for p in db.query(AssistantPlanRun).filter(AssistantPlanRun.id.in_(plan_ids)).all()}
        if plan_ids
        else {}
    )

    from app.assistant import plans as plans_svc

    out: list[MessageOut] = []
    for r in rows:
        meta = dict(r.meta_json or {})
        if r.role == "assistant":
            msg_actions: list[dict[str, Any]] = []
            msg_plans: list[dict[str, Any]] = []
            seen_a: set[int] = set()
            seen_p: set[int] = set()
            for t in meta.get("trace") or []:
                if not isinstance(t, dict):
                    continue
                aid = t.get("action_id")
                if aid and int(aid) not in seen_a and int(aid) in actions_map:
                    seen_a.add(int(aid))
                    a = actions_map[int(aid)]
                    msg_actions.append(
                        {
                            "action_id": a.id,
                            "type": a.action_type,
                            "payload": a.payload,
                            "status": a.status,
                            "result": a.result,
                            "expires_at": a.expires_at.isoformat() if a.expires_at else None,
                        }
                    )
                pid = t.get("plan_id")
                if pid and int(pid) not in seen_p and int(pid) in plans_map:
                    seen_p.add(int(pid))
                    p = plans_map[int(pid)]
                    try:
                        steps_view = plans_svc.run_steps_view(db, p.id)
                    except Exception:  # noqa: BLE001
                        steps_view = []
                    msg_plans.append(
                        {
                            "plan_id": p.id,
                            "goal": p.goal,
                            "status": p.status,
                            "failure_policy": p.failure_policy,
                            "steps": steps_view,
                        }
                    )
            if msg_actions:
                meta["actions"] = msg_actions
            if msg_plans:
                meta["plans"] = msg_plans
        out.append(
            MessageOut(
                id=r.id,
                role=r.role,
                content=r.content,
                meta=meta,
                created_at=r.created_at,
            )
        )
    return out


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
    workspace_context: dict[str, Any] = Field(default_factory=dict)
    attachments: list[Any] = Field(default_factory=list)
    stream: bool = True


def _extract_attachment_ids(attachments: list[Any]) -> list[int]:
    ids: list[int] = []
    for item in attachments[:10]:
        raw = item.get("resource_id") if isinstance(item, dict) else item
        try:
            val = int(raw)
            if val > 0:
                ids.append(val)
        except (TypeError, ValueError):
            continue
    return ids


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


async def _stream_turn(
    conversation_id: int,
    content: str,
    context_page: str,
    workspace_context: dict[str, Any],
    attachment_ids: list[int],
    user_id: int,
):
    """真流式异步 SSE 生成器：有界线程池执行 run_turn_stream 并经 asyncio.Queue 实时推送事件。"""
    import asyncio
    from app.db import SessionLocal
    from app.assistant import plans as plans_svc
    from app.assistant.service import (
        AssistantConfigurationError,
        AssistantRateLimitError,
        hourly_usage,
        run_turn_stream,
    )
    from app.short_drama.ai_service import AIConfigurationError, AIResponseError

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    def emit(event: str, data: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, _sse_event(event, data))

    def worker() -> None:
        db = SessionLocal()
        try:
            user = db.get(User, user_id)
            conversation = db.get(AssistantConversation, conversation_id)
            if user is None or conversation is None:
                emit("error", {"code": "not_found", "message": "会话不存在"})
                return
            emit("meta", {"conversation_id": conversation.id, "model": "assistant", "turns_used": hourly_usage(db, user.id)})
            message_row: AssistantMessage | None = None
            trace: list[dict[str, Any]] = []
            try:
                for ev_type, ev_val in run_turn_stream(
                    db,
                    user,
                    conversation,
                    content,
                    context_page=context_page,
                    workspace_context=workspace_context,
                    attachments=attachment_ids,
                ):
                    if ev_type == "tool":
                        emit(
                            "tool",
                            {
                                "name": ev_val.get("name"),
                                "status": ev_val.get("status"),
                                "summary": ev_val.get("summary"),
                                "elapsed_ms": ev_val.get("elapsed_ms"),
                            },
                        )
                    elif ev_type == "canvas_op":
                        emit("canvas_op", ev_val)
                    elif ev_type == "timeline_op":
                        emit("timeline_op", ev_val)
                    elif ev_type == "action":
                        action_row = db.get(AssistantAction, int(ev_val))
                        if action_row is not None and action_row.status == "pending":
                            emit(
                                "action",
                                {
                                    "action_id": action_row.id,
                                    "type": action_row.action_type,
                                    "payload": action_row.payload,
                                    "status": action_row.status,
                                    "expires_at": action_row.expires_at.isoformat() if action_row.expires_at else None,
                                },
                            )
                    elif ev_type == "plan":
                        plan_row = db.get(AssistantPlanRun, int(ev_val))
                        if plan_row is not None:
                            try:
                                steps_view = plans_svc.run_steps_view(db, plan_row.id)
                            except Exception:  # noqa: BLE001
                                steps_view = []
                            emit(
                                "plan",
                                {
                                    "plan_id": plan_row.id,
                                    "goal": plan_row.goal,
                                    "status": plan_row.status,
                                    "failure_policy": plan_row.failure_policy,
                                    "steps": steps_view,
                                },
                            )
                    elif ev_type == "token":
                        emit("token", {"delta": ev_val})
                    elif ev_type == "done":
                        message_row, trace = ev_val
                db.commit()
                if message_row is not None:
                    db.refresh(message_row)
            except AssistantRateLimitError as exc:
                db.rollback()
                used = hourly_usage(db, user.id)
                emit(
                    "error",
                    {"code": "limit_reached", "message": str(exc), "turns_used": used, "limit": settings.assistant_rate_limit_per_hour},
                )
                return
            except (AssistantConfigurationError, AIConfigurationError) as exc:
                db.rollback()
                emit("error", {"code": "provider_unavailable", "message": str(exc)})
                return
            except (AIResponseError, Exception) as exc:  # noqa: BLE001 — SSE 内折叠
                db.rollback()
                emit("error", {"code": "assistant_failed", "message": f"助手处理失败：{exc}"})
                return

            if message_row is not None:
                payload = {"message": MessageOut.model_validate(message_row).model_dump(mode="json"), "trace": trace}
                emit("done", {"finish_reason": "stop", "payload": payload})
        finally:
            db.close()
            loop.call_soon_threadsafe(queue.put_nowait, None)

    _SSE_EXECUTOR.submit(worker)
    while True:
        chunk = await queue.get()
        if chunk is None:
            break
        yield chunk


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
    attachment_ids = _extract_attachment_ids(body.attachments)
    wants_stream = body.stream or "text/event-stream" in (request.headers.get("accept") or "")
    if wants_stream:
        conversation_id_val = conversation.id
        user_id_val = user.id
        db.commit()  # 提前提交 _prepare_turn 中更新的会话标题，供独立流式线程读取
        db.close()   # 立即归还连接池，不在整个 SSE 流式周期内白占一条 DB 连接
        return StreamingResponse(
            _stream_turn(
                conversation_id_val,
                content,
                body.context_page,
                body.workspace_context,
                attachment_ids,
                user_id_val,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    return _run_turn_json(conversation, content, body.context_page, user, db, body.workspace_context, attachment_ids)


def _run_turn_json(
    conversation: AssistantConversation,
    content: str,
    context_page: str,
    user: CurrentUser,
    db: DBSession,
    workspace_context: dict[str, Any] | None = None,
    attachment_ids: list[int] | None = None,
) -> TurnOut:
    from app.assistant.service import (
        AssistantConfigurationError,
        AssistantRateLimitError,
        run_turn,
    )
    from app.short_drama.ai_service import AIConfigurationError, AIResponseError

    try:
        message_row, trace = run_turn(
            db,
            user,
            conversation,
            content,
            context_page,
            workspace_context=workspace_context,
            attachments=attachment_ids,
        )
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
