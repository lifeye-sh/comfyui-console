"""AI 助手服务层（B 期只读问答：Agent 循环）。

docs/v4-ai-assistant-product-plan.md §5.6 单轮循环：
system(身份+规则) + 工具清单(按角色) + 能力摘要 + 最近 N 条历史 +
本轮用户消息 → LLM(tools, tool_choice=auto) → tool_calls 校验并执行
（registry.dispatch，非 admin 自动拒绝 admin_only 工具）→ 角色为 tool
的结构化结果回灌 → 最多 settings.assistant_max_tool_rounds 轮 →
无 tool_calls 时取 content 作为回答。

LLM 调用完全复用 `backend/app/short_drama/ai_service.py` 的
provider/_endpoint/decrypt_api_key；本次调用按 operation="assistant_chat"
落 AIGenerationRecord（含 usage/token/耗时），每轮一张记录（不含工具）。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AIGenerationRecord, AssistantAction, AssistantMessage, AssistantUsage
from app.assistant import actions, plans, prompts
from app.assistant.tools import registry
from app.short_drama.ai_service import _endpoint, decrypt_api_key, provider

logger = logging.getLogger(__name__)


class AssistantConfigurationError(RuntimeError):
    """助手未启用或没有可用文本模型供应商。"""


class AssistantRateLimitError(AssistantConfigurationError):
    """每小时配额耗尽（docs/v4 §5.8/§4.8：前端展示「X 分钟后再来」）。"""


def hourly_usage(db: Session, user_id: int) -> int:
    """最近 1 小时（滚动窗口）该用户的对话轮次数。"""
    horizon = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
    return (
        db.query(func.count(AssistantUsage.id))
        .filter(AssistantUsage.owner_id == user_id, AssistantUsage.turn_at >= horizon)
        .scalar()
        or 0
    )


def _check_rate_limit(db: Session, user_id: int) -> None:
    """每小时配额：超出 assistant_rate_limit_per_hour 抛 AssistantRateLimitError（429/limit_reached）。"""
    limit = settings.assistant_rate_limit_per_hour
    if limit <= 0:
        return  # ≤0 视为不限
    used = hourly_usage(db, user_id)
    if used >= limit:
        raise AssistantRateLimitError(
            f"每小时对话已达上限（{used}/{limit}），请稍后再来"
        )


def history_messages(db: Session, conversation_id: int, user_id: int, limit: int | None = None) -> list[dict[str, str]]:
    """最近 N 条历史（A 期 CRUD 面），旧→新。"""
    cap = limit if limit is not None else settings.assistant_context_messages
    rows = (
        db.query(AssistantMessage)
        .filter(AssistantMessage.conversation_id == conversation_id)
        .order_by(AssistantMessage.id.desc())
        .limit(max(1, cap))
        .all()
    )
    return [{"role": r.role, "content": r.content} for r in reversed(rows)]


def _chat_call(
    db: Session,
    user: Any,
    provider_config: Any,
    messages: list[dict[str, Any]],
    tools: list[dict] | None,
) -> tuple[dict[str, Any], int, int]:
    """同步调用 OpenAI 兼容 chat/completions，返回 (message, in_tokens, out_tokens)。"""
    payload: dict[str, Any] = {
        "model": provider_config.model,
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": provider_config.max_tokens,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    response = httpx.post(
        _endpoint(provider_config.base_url),
        headers={"Authorization": f"Bearer {decrypt_api_key(provider_config.api_key_encrypted)}", "Content-Type": "application/json"},
        json=payload,
        timeout=provider_config.timeout_seconds,
    )
    response.raise_for_status()
    body = response.json()
    choice = (body.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    usage = body.get("usage") or {}
    return message, int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


def run_turn(
    db: Session,
    user: Any,
    conversation: Any,
    user_message: str,
    context_page: str = "",
) -> tuple[AssistantMessage, list[dict[str, Any]]]:
    """执行一轮对话：返回 (assistant 消息行, 本轮工具调用 trace)。

    trace 元素形如 {"name","status","args","summary","elapsed_ms"}，
    SSE 层用它发 tool 事件；消息 meta 里也带一份完整 trace。
    db.commit() 由调用方（SSE 路由在生成器内）负责。
    """
    if not settings.assistant_enabled:
        raise AssistantConfigurationError("助手未启用")
    _check_rate_limit(db, user.id)
    provider_config = provider(db, None)  # 复用默认文本供应商；无配置抛 AIConfigurationError

    trace: list[dict[str, Any]] = []
    user_id = user.id
    role = getattr(user, "role", "user")

    # ---- 1. 组装消息（system + 历史截断 + 本轮用户消息） ----
    tool_names = registry.tool_names_for_role(role)
    system_prompt = prompts.build_system_prompt(
        tools_level=settings.assistant_tools_enabled,
        tool_names=tool_names,
        capabilities=prompts.summarize_generation_capabilities(db),
        context_page=context_page,
    )
    llm_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    llm_messages.extend(history_messages(db, conversation.id, user_id))
    llm_messages.append({"role": "user", "content": user_message})

    tools_payload = registry.openai_tools_payload(role, settings.assistant_tools_enabled)
    input_tokens = 0
    output_tokens = 0
    started = time.time()

    # ---- 2. 计划单 handler 注入（draft_plan 需要 conversation 上下文，docs/v4 §3.5） ----
    def _draft_plan(db_: Session, user_: Any, args_: dict) -> dict:
        if settings.assistant_tools_enabled == "l0":
            return {"ok": False, "code": "plan_disabled", "message": "当前等级未开放计划功能"}
        goal = str(args_.get("goal") or "")[:500]
        steps_raw = args_.get("steps") or []
        policy = str(args_.get("failure_policy") or "stop")
        try:
            run = plans.create_plan(
                db_,
                conversation_id=conversation.id,
                owner_id=user_id,
                goal=goal,
                steps_raw=steps_raw,
                failure_policy=policy,
            )
        except plans.PlanError as exc:
            return {"ok": False, "code": "plan_invalid", "message": str(exc)}
        from app.schemas.assistant import PlanStepOut

        steps_view = [
            PlanStepOut(step_no=i + 1, step_type=s["step_type"], tool=s["tool"], title=s.get("title") or "",
                        args=s.get("args") or {}, depends_on=s.get("depends_on") or [], status="pending").model_dump()
            for i, s in enumerate(run.steps or [])
        ]
        return {
            "ok": True,
            "plan_id": run.id,
            "status": run.status,
            "steps": steps_view,
            "message": "计划已生成，等待用户在计划卡上确认后开始执行。",
        }

    registry.set_plan_handler(_draft_plan)

    # ---- 2. Agent 循环（≤ assistant_max_tool_rounds） ----
    final_text = ""
    for _round in range(max(1, settings.assistant_max_tool_rounds)):
        message, pt, ct = _chat_call(db, user, provider_config, llm_messages, tools_payload)
        input_tokens += pt
        output_tokens += ct

        tool_calls = message.get("tool_calls") or []
        content = message.get("content") or ""

        if not tool_calls:
            final_text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            break

        llm_messages.append(
            {
                "role": "assistant",
                "content": content or "",
                "tool_calls": tool_calls,
            }
        )
        for call in tool_calls:
            fn = call.get("function") or {}
            name = fn.get("name") or ""
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})
            except (TypeError, ValueError):
                args = {}
            t_started = time.time()
            result: dict[str, Any] = registry.dispatch(db, user, name, args)
            elapsed = round((time.time() - t_started) * 1000)
            trace.append(
                {
                    "name": name,
                    "status": "ok" if result.get("ok") else "error",
                    "code": result.get("code"),
                    "args": args,
                    "summary": _summarize_result(result),
                    "elapsed_ms": elapsed,
                }
            )
            # ---- L1 工具：把提案持久化为待确认动作（两阶段确认，docs/v4 §4.4） ----
            if result.get("ok") and name == "draft_generation" and settings.assistant_tools_enabled != "l0":
                actions.create_action(
                    db,
                    conversation_id=conversation.id,
                    message_id=None,
                    owner_id=user_id,
                    action_type="submit_generation",
                    payload={"draft": args, "result": result},
                    idempotency_key=actions.action_idempotency_key(
                        conversation.id, None, "submit_generation", {"draft": args}
                    ),
                )
                db.flush()
                pending = (
                    db.query(AssistantAction)
                    .filter(
                        AssistantAction.conversation_id == conversation.id,
                        AssistantAction.idempotency_key
                        == actions.action_idempotency_key(conversation.id, None, "submit_generation", {"draft": args}),
                    )
                    .first()
                )
                if pending is not None:
                    trace.append(
                        {
                            "name": "draft_generation",
                            "status": "action",
                            "code": None,
                            "args": {},
                            "summary": f"已生成提案 #{pending.id}，等待用户确认",
                            "elapsed_ms": 0,
                            "action_id": pending.id,
                        }
                    )
            # ---- L3/Admin 高危工具：提案阶段只落确认动作（永不免确认） ----
            _ACTION_TOOL_TYPES = {
                "cancel_tasks": "cancel_tasks",
                "retry_tasks": "retry_tasks",
                "regenerate_task": "regenerate_task",
                "delete_resources": "delete_resources",
                "test_workflow": "test_workflow",
                "publish_config": "publish_config",
                "rollback_config": "rollback_config",
                "toggle_provider": "toggle_provider",
                "edit_config_draft": "edit_config_draft",
                "edit_settings": "edit_settings",
                "save_user": "save_user",
                "resubmit_task": "resubmit_task",
            }
            if (
                result.get("ok")
                and (name in registry.L3_TOOLS or name in registry.ADMIN_TOOLS)
                and result.get("action_required")
                and settings.assistant_tools_enabled not in ("l0",)
            ):
                action_type = result.get("action_type") or _ACTION_TOOL_TYPES.get(name) or name
                l3_key = actions.action_idempotency_key(conversation.id, None, action_type, {"args": args})
                pending = (
                    db.query(AssistantAction)
                    .filter(
                        AssistantAction.conversation_id == conversation.id,
                        AssistantAction.idempotency_key == l3_key,
                    )
                    .first()
                )
                if pending is None:
                    pending = actions.create_action(
                        db,
                        conversation_id=conversation.id,
                        message_id=None,
                        owner_id=user_id,
                        action_type=action_type,
                        payload={"args": args, "proposal": result},
                        idempotency_key=l3_key,
                    )
                trace.append(
                    {
                        "name": name,
                        "status": "action",
                        "code": None,
                        "args": {},
                        "summary": f"已生成高危操作提案 #{pending.id}（{action_type}），等待用户确认",
                        "elapsed_ms": 0,
                        "action_id": pending.id,
                    }
                )
            # ---- L2 工具：计划单生成成功 → trace 标记 plan，由 SSE 层发 plan 事件 ----
            if result.get("ok") and name == "draft_plan" and result.get("plan_id"):
                trace.append(
                    {
                        "name": "draft_plan",
                        "status": "plan",
                        "code": None,
                        "args": {},
                        "summary": f"已生成计划 #{result['plan_id']}（{len(result.get('steps') or [])} 步），等待用户确认",
                        "elapsed_ms": 0,
                        "plan_id": result["plan_id"],
                    }
                )
            llm_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id") or name,
                    "content": json.dumps(_budget_result(result), ensure_ascii=False),
                }
            )
    else:
        # 轮次耗尽仍要工具调用：直接交回模型强制收口
        message, pt, ct = _chat_call(db, user, provider_config, llm_messages, None)
        input_tokens += pt
        output_tokens += ct
        final_text = message.get("content") or "（本轮工具调用超出上限，未能给出结论，请换个更具体的问题）"

    if not final_text:
        final_text = "（我没有生成有效回答，请换个问法。）"

    # ---- 3. 落库：用户消息 + 助手消息 + usage + AIGenerationRecord ----
    user_row = AssistantMessage(
        conversation_id=conversation.id,
        role="user",
        content=user_message,
        meta_json={"context_page": context_page} if context_page else {},
    )
    db.add(user_row)

    total_tokens = input_tokens + output_tokens
    record = AIGenerationRecord(
        owner_id=user_id,
        provider_config_id=provider_config.id,
        operation="assistant_chat",
        model=provider_config.model,
        status="succeeded",
        request_snapshot={"messages_count": len(llm_messages), "tool_rounds": len(trace)},
        response_snapshot={"reply": final_text[:20000]},
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        duration_ms=round((time.time() - started) * 1000),
    )
    db.add(record)

    assistant_row = AssistantMessage(
        conversation_id=conversation.id,
        role="assistant",
        content=final_text,
        meta_json={"trace": trace, "record_id": record.id, "model": provider_config.model},
    )
    db.add(assistant_row)

    db.add(
        AssistantUsage(
            owner_id=user_id,
            conversation_id=conversation.id,
            turn_at=datetime.now(timezone.utc).replace(tzinfo=None),
            tool_calls=len(trace),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
    )

    conversation.last_message_at = assistant_row.created_at
    return assistant_row, trace


def _summarize_result(result: dict[str, Any]) -> str:
    """给 trace/SSE 的单行摘要（≤240 字符，docs/v4 §5.5 预算）。"""
    if not result.get("ok"):
        return f"{result.get('code')}: {result.get('message')}"[:240]
    data = result.get("data")
    if isinstance(data, list):
        return f"{len(data)} 项（共 {result.get('total', len(data))}）"
    if isinstance(data, dict):
        keys = list(data.keys())[:6]
        return "{" + ", ".join(keys) + "}"[:240]
    if isinstance(data, str):
        return data[:240]
    return "ok"


def _budget_result(result: dict[str, Any]) -> dict[str, Any]:
    """回灌给 LLM 的工具结果（≤2KB 截断预算）。"""
    payload = {"ok": result.get("ok", False), "code": result.get("code"), "message": result.get("message")}
    if not result.get("ok"):
        return payload
    serialized = json.dumps(result.get("data"), ensure_ascii=False)
    if serialized and len(serialized.encode("utf-8")) > 2048:
        payload["data"] = json.loads(
            bytes(serialized[:1024], "utf-8").decode("utf-8", errors="ignore") or '"…"',
        )
        payload["truncated"] = True
    else:
        payload["data"] = result.get("data")
        if result.get("total") is not None:
            payload["total"] = result["total"]
    return payload
