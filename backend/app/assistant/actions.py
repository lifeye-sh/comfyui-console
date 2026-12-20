"""两阶段确认动作服务（docs/v4 §4.4 确认与撤销 / §5.7 生成落地时序）。

create_action：把 draft_generation 工具产出的提案持久化为
AssistantAction(status=pending, expires_at=now+TTL, idempotency_key=sha256)；
confirm/cancel 由 API 层调用：
- confirm → guard（存在/归属/未过期/pending）→ 幂等（status==confirmed
  直接回 result）→ payload 重新走 draft 校验（服务端为准）→ 创建
  Batch(source="manual") 并 submit_batch → 失败 action.status=failed
  逐行错误；成功写入 result={batch_id,task_ids}。
- cancel → pending→rejected（撤销语义沿用模型 rejected 状态）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models import AssistantAction, Batch, GenerationType, Task
from app.schemas.assistant import GenerationDraftIn

logger = logging.getLogger(__name__)


class ActionError(Exception):
    """确认/取消失败的结构化异常（message 面向用户）。"""


def create_action(
    db: Session,
    conversation_id: int,
    message_id: int | None,
    owner_id: int,
    action_type: str,
    payload: dict,
    idempotency_key: str | None = None,
) -> AssistantAction:
    """持久化一个待确认动作；幂等键命中则直接返回已有行（docs/v4 §5.8）。"""
    key = idempotency_key or action_idempotency_key(conversation_id, message_id, action_type, payload)
    existing = db.query(AssistantAction).filter(AssistantAction.idempotency_key == key).first()
    if existing is not None:
        return existing
    action = AssistantAction(
        conversation_id=conversation_id,
        message_id=message_id,
        owner_id=owner_id,
        action_type=action_type,
        payload=payload,
        idempotency_key=key,
        status="pending",
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=max(30, settings.assistant_action_ttl)),
    )
    db.add(action)
    db.flush()  # 拿 id；不 commit（调用方决定）
    return action


def action_idempotency_key(
    conversation_id: int | None,
    message_id: int | None,
    action_type: str,
    payload: dict,
) -> str:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    raw = f"{conversation_id}|{message_id}|{action_type}|{body}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _get_own(db: Session, action_id: int, user: Any) -> AssistantAction:
    action = db.get(AssistantAction, action_id)
    if action is None or action.owner_id != user.id:
        raise ActionError("操作不存在")
    return action


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime | None) -> datetime | None:
    """SQLite 读回 naive datetime，统一补 UTC tz 后再比较。"""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _guard_pending(action: AssistantAction) -> None:
    if action.status == "confirmed":
        raise ActionError("该操作已确认执行过")
    if action.status == "rejected":
        raise ActionError("该操作已被取消")
    if action.status == "failed":
        raise ActionError("该操作执行失败，请重新发起")
    expires = _as_aware(action.expires_at)
    if action.status == "expired" or (expires and expires < _now()):
        action.status = "expired"
        raise ActionError("确认已超时（15 分钟），请重新发起")


def cancel_action(db: Session, action_id: int, user: Any) -> AssistantAction:
    action = _get_own(db, action_id, user)
    if action.status != "pending":
        raise ActionError("只能取消待确认的操作")
    action.status = "rejected"
    db.commit()
    return action


def confirm_action(db: Session, action_id: int, user: Any) -> dict:
    """确认执行。返回 {batch_id, task_ids}；幂等重复确认回同一结果。

    幂等优先于状态守卫：已确认且已有 result 的动作重复确认（前端连点）
    直接回同一结果，不报错（docs/v4 §8 验收 |9|）。
    """
    action = _get_own(db, action_id, user)
    if action.status == "confirmed":
        if action.result:
            return dict(action.result)
        raise ActionError("该操作已确认执行过")
    _guard_pending(action)
    if action.action_type != "submit_generation" and action.action_type not in _EXECUTOR_TYPES:
        raise ActionError(f"不支持的动作类型：{action.action_type}")
    action.status = "confirmed"
    action.confirmed_at = datetime.now(timezone.utc)
    db.flush()

    try:
        if action.action_type == "submit_generation":
            result = _execute_generation(db, action)
        else:
            result = _execute_confirmed(db, action)
            _audit_action(db, action, result)
    except ActionError:
        action.status = "failed"
        db.commit()
        raise
    except Exception as exc:  # noqa: BLE001 — 执行异常折叠
        action.status = "failed"
        action.result = {"error": f"执行失败：{exc}"}
        db.commit()
        logger.warning("assistant action %s failed: %s", action.id, exc)
        raise ActionError(f"执行失败：{exc}") from exc

    action.result = result
    db.commit()
    return result


def _execute_generation(db: Session, action: AssistantAction) -> dict:
    """按 payload 重新校验并提交（服务端为准，忽略前端回传）。"""
    from app.services import batch_service
    from app.schemas.schemas import BatchCreateIn, BatchRowIn

    payload = action.payload or {}
    draft_args = payload.get("draft") or {}
    body = GenerationDraftIn(
        code=str(draft_args.get("code") or ""),
        params=draft_args.get("params") or {},
        inputs=draft_args.get("inputs") or {},
        count=int(draft_args.get("count") or 1),
        name=str(draft_args.get("name") or ""),
        execution=draft_args.get("execution"),
        workflow_version_id=draft_args.get("workflow_version_id") or (payload.get("result") or {}).get("workflow_version_id"),
    )
    if not body.code:
        raise ActionError("提案缺少生成类型")

    from app.assistant.tools.generation import draft_generation

    user = _owner_proxy(db, action.owner_id)
    draft = draft_generation(db, user, body.model_dump())
    if not draft.get("ok"):
        raise ActionError(str(draft.get("message") or "提案已失效"))

    params = dict(draft.get("normalized_params") or {})
    gt = db.get(GenerationType, draft["type_id"])
    if gt is None:
        raise ActionError("生成类型不存在")

    count = max(1, min(int(draft.get("count") or 1), MAX_ACTION_COUNT))
    batch_body = BatchCreateIn(
        name=str(body.name or f"AI 助手·{gt.name}×{count}"),
        generation_type_id=gt.id,
        workflow_version_id=draft.get("workflow_version_id") if draft.get("execution") == "comfyui" else None,
        global_params={"assistant_action_id": action.id},
        rows=[
            BatchRowIn(row_no=i, generation_type_id=gt.id, params=dict(params))
            for i in range(count)
        ],
    )
    batch = batch_service.create_batch(db, batch_body, action.owner_id)
    submitted = batch_service.submit_batch(db, batch, commit=False)
    if submitted.get("invalid", 0) > 0:
        errors: list[str] = []
        for t in batch.tasks:
            if t.error:
                errors.append(f"#{t.id}: {t.error}")
        batch_id = batch.id
        db.rollback()
        # create_batch 内部已 commit：显式清理未入队的批次与其任务行
        stale = db.get(Batch, batch_id)
        if stale is not None:
            for t in list(stale.tasks):
                db.delete(t)
            db.delete(stale)
            db.commit()
        raise ActionError("；".join(dict.fromkeys(errors))[:500])
    db.commit()
    task_ids = [t.id for t in db.query(Task).filter(Task.batch_id == batch.id).order_by(Task.row_no).all()]
    return {"batch_id": batch.id, "task_ids": task_ids, "enqueued": submitted.get("enqueued", 0)}


def _owner_proxy(db: Session, owner_id: int) -> Any:
    """取 owner 行作为 user 传参（draft 校验需要 user.id/role）。"""
    from app.models import User

    return db.get(User, owner_id)


# E 期：L3/Admin 高危动作类型（confirm 时经 tools.danger.execute_confirmed 分派）
_EXECUTOR_TYPES = {
    "cancel_tasks", "retry_tasks", "regenerate_task", "delete_resources",
    "test_workflow", "publish_config", "rollback_config", "toggle_provider",
    "edit_config_draft", "edit_settings", "save_user", "resubmit_task",
    "canvas_run_nodes", "canvas_delete_nodes",
    "timeline_clear", "timeline_start_render",
}


def _execute_confirmed(db: Session, action: AssistantAction) -> dict:
    if action.action_type in ("canvas_run_nodes", "canvas_delete_nodes"):
        from app.assistant.tools import canvas

        return canvas.execute_confirmed_canvas_action(db, action)
    if action.action_type in ("timeline_clear", "timeline_start_render"):
        from app.assistant.tools import timeline

        return timeline.execute_confirmed_timeline_action(db, action)
    from app.assistant.tools import danger

    return danger.execute_confirmed(db, action)


def _audit_action(db: Session, action: AssistantAction, result: dict) -> None:
    """高危执行落审计（action=assistant.<type>，target_type=assistant_action）。"""
    from app.services import audit_service

    try:
        audit_service.log(
            db,
            action.owner_id,
            f"assistant.{action.action_type}",
            "assistant_action",
            action.id,
            json.dumps({"result": result}, ensure_ascii=False, default=str)[:2000],
        )
    except Exception as exc:  # noqa: BLE001 — 审计失败不影响主流程（仅告警）
        logger.warning("assistant audit for action %s failed: %s", action.id, exc)


MAX_ACTION_COUNT = 8


def draft_expired_cleanup(db: Session) -> int:
    """把过期 pending 置 expired（供后台/测试调用，非必须路径）。"""
    now = _now()
    horizon = now.replace(tzinfo=None)  # SQLite 存 naive，比较用 naive
    rows = (
        db.query(AssistantAction)
        .filter(AssistantAction.status == "pending", AssistantAction.expires_at < horizon)
        .all()
    )
    for row in rows:
        row.status = "expired"
    if rows:
        db.commit()
    return len(rows)


def generate_request_key() -> str:
    return uuid.uuid4().hex
