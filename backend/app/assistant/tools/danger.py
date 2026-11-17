"""L3 高危工具（docs/v4 §5.5 L3 表）与 Admin 工具。

架构约定（与 C 期两阶段确认一致）：
- 提案阶段（本模块 handler）：只做校验与预览，无任何副作用，返回
  ``{"ok": True, "action_required": True, "action_type": <工具名>, "preview": {...}}``。
  service.run_turn 检测到 action_required 后走 actions.create_action 落
  AssistantAction(status=pending)，由用户在确认卡上 confirm。
- 执行阶段（EXECUTORS 映射）：仅在 actions.confirm_action 确认时执行，
  以服务端 payload["args"] 为准重新校验（忽略前端回传）。

红线（docs/v4 §6）：素材只入回收站（soft delete），绝不 purge；
edit_settings 仅白名单键；Admin 工具只对 admin 角色注册。
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.models import (
    AIProviderConfig,
    AuditLog,
    Batch,
    GenerationTypeConfigVersion,
    GenerationType,
    ImageProviderConfig,
    Resource,
    Setting,
    Task,
    User,
)
from app.services import generation_type_config_service as config_service
from app.services import task_service

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = {"PENDING", "DISPATCHING", "QUEUED", "RUNNING", "FINALIZING"}
RETRYABLE_STATUSES = {"FAILED", "CANCELLED"}

# edit_settings 白名单（docs/v4 §5.5）：仅这些前缀的键可写；密钥类键永不通过。
_SETTING_ALLOWED_PREFIXES = ("select_options.", "ui.", "assistant.")
_SETTING_FORBIDDEN_MARKS = ("password", "secret", "token", "api_key", "key_encrypted")


def _limit_ids(value: Any, cap: int) -> list[int]:
    if not isinstance(value, list):
        return []
    out: list[int] = []
    for item in value:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return list(dict.fromkeys(out))[:cap]


def _proposal(name: str, preview: dict, message: str) -> dict:
    return {
        "ok": True,
        "action_required": True,
        "action_type": name,
        "preview": preview,
        "message": message,
    }


def _args(action_or_args: Any) -> Any:
    payload = getattr(action_or_args, "payload", None)
    if payload is not None:
        return payload.get("args") or {}
    return action_or_args or {}


# ------------------------------------------------------------------ 提案 handler（db, user, args -> dict）

def cancel_tasks(db: Session, user: Any, args: dict) -> dict:
    ids = _limit_ids(args.get("task_ids"), 8)
    if not ids:
        return {"ok": False, "code": "invalid_args", "message": "缺少 task_ids"}
    rows, preview = [], []
    for tid in ids:
        t = db.get(Task, tid)
        if t is None:
            return {"ok": False, "code": "task_not_found", "message": f"任务 {tid} 不存在"}
        if t.user_id != user.id and user.role != "admin":
            return {"ok": False, "code": "forbidden", "message": "包含他人任务，无法提案"}
        if t.status not in ACTIVE_STATUSES:
            return {"ok": False, "code": "bad_state", "message": f"任务 {tid} 状态 {t.status} 不可取消"}
        preview.append({"task_id": tid, "status": t.status})
        rows.append(tid)
    return _proposal("cancel_tasks", {"task_ids": rows}, f"将取消 {len(rows)} 个任务，请确认")


def retry_tasks(db: Session, user: Any, args: dict) -> dict:
    ids = _limit_ids(args.get("task_ids"), 8)
    if not ids:
        return {"ok": False, "code": "invalid_args", "message": "缺少 task_ids"}
    rows = []
    for tid in ids:
        t = db.get(Task, tid)
        if t is None:
            return {"ok": False, "code": "task_not_found", "message": f"任务 {tid} 不存在"}
        if t.user_id != user.id and user.role != "admin":
            return {"ok": False, "code": "forbidden", "message": "包含他人任务，无法提案"}
        if t.status not in RETRYABLE_STATUSES:
            return {"ok": False, "code": "bad_state", "message": f"任务 {tid} 状态 {t.status} 不可重试"}
        rows.append(tid)
    return _proposal("retry_tasks", {"task_ids": rows}, f"将重试 {len(rows)} 个失败任务，请确认")


def _one_task(db: Session, user: Any, args: dict) -> Task:
    try:
        tid = int(args.get("task_id"))
    except (TypeError, ValueError):
        raise ValueError("缺少 task_id")
    t = db.get(Task, tid)
    if t is None:
        raise ValueError(f"任务 {tid} 不存在")
    if t.user_id != user.id and user.role != "admin":
        raise ValueError("无权操作该任务")
    return t


def regenerate_task(db: Session, user: Any, args: dict) -> dict:
    t = _one_task(db, user, args)
    if t.status not in ("SUCCESS", "FAILED"):
        return {"ok": False, "code": "bad_state", "message": "仅已完成或失败的任务可以重新生成"}
    return _proposal("regenerate_task", {"task_id": t.id, "source_status": t.status}, "将按原参数重新生成一个新任务，请确认")


def delete_resources(db: Session, user: Any, args: dict) -> dict:
    ids = _limit_ids(args.get("resource_ids"), 10)
    if not ids:
        return {"ok": False, "code": "invalid_args", "message": "缺少 resource_ids"}
    rows = []
    for rid in ids:
        r = db.get(Resource, rid)
        if r is None or r.deleted_at is not None:
            return {"ok": False, "code": "resource_not_found", "message": f"素材 {rid} 不存在或已在回收站"}
        if r.owner_id != user.id and user.role != "admin":
            return {"ok": False, "code": "forbidden", "message": "包含他人素材，无法提案"}
        rows.append({"resource_id": rid, "filename": (r.filename or "")[:40]})
    return _proposal("delete_resources", {"items": rows, "note": "移入回收站，不物理删除"}, f"将把 {len(rows)} 个素材移入回收站，请确认")


def test_workflow(db: Session, user: Any, args: dict) -> dict:
    try:
        wid = int(args.get("workflow_id"))
        vid = int(args.get("version_id"))
        node_id = int(args.get("node_id"))
    except (TypeError, ValueError):
        return {"ok": False, "code": "invalid_args", "message": "需要 workflow_id / version_id / node_id"}
    params = args.get("params") if isinstance(args.get("params"), dict) else {}
    return _proposal(
        "test_workflow",
        {"workflow_id": wid, "version_id": vid, "node_id": node_id, "params": params},
        "将实际占用一个计算节点试跑工作流（约 ≤ 2 分钟），请确认",
    )


def publish_config(db: Session, user: Any, args: dict) -> dict:
    try:
        type_id = int(args.get("type_id"))
    except (TypeError, ValueError):
        return {"ok": False, "code": "invalid_args", "message": "缺少 type_id"}
    gt = db.get(GenerationType, type_id)
    if gt is None or gt.deleted_at is not None:
        return {"ok": False, "code": "type_not_found", "message": "生成类型不存在"}
    draft = config_service.get_or_create_draft(db, gt, user.id)
    if draft.status != "draft":
        return {"ok": False, "code": "no_draft", "message": "该类型当前没有待发布草稿"}
    validation = config_service.validate_config(db, gt, draft.config)
    errors = validation.get("errors") or []
    preview = {
        "type_id": type_id, "type_name": gt.name, "draft_version_id": draft.id,
        "validation_errors": errors[:10], "will_effect": "发布后新任务立即使用新配置",
    }
    return _proposal(
        "publish_config", preview,
        (f"将发布「{gt.name}」配置草稿 v{draft.version}，新任务立即生效，请确认"
         if not errors else f"草稿存在 {len(errors)} 条校验问题（详见确认卡），确认前建议先 validate_config"),
    )


def rollback_config(db: Session, user: Any, args: dict) -> dict:
    try:
        type_id = int(args.get("type_id"))
        source_version_id = int(args.get("source_version_id"))
    except (TypeError, ValueError):
        return {"ok": False, "code": "invalid_args", "message": "需要 type_id 与 source_version_id"}
    gt = db.get(GenerationType, type_id)
    if gt is None:
        return {"ok": False, "code": "type_not_found", "message": "生成类型不存在"}
    source = config_service.get_version(db, type_id, source_version_id)
    if source is None:
        return {"ok": False, "code": "version_not_found", "message": "配置版本不存在"}
    return _proposal(
        "rollback_config",
        {"type_id": type_id, "source_version_id": source.id, "source_version": source.version},
        f"将把「{gt.name}」配置回滚到已发布版本 v{source.version}，请确认",
    )


def toggle_provider(db: Session, user: Any, args: dict) -> dict:
    try:
        provider_id = int(args.get("provider_id"))
    except (TypeError, ValueError):
        return {"ok": False, "code": "invalid_args", "message": "缺少 provider_id"}
    enabled = args.get("enabled")
    if not isinstance(enabled, bool):
        return {"ok": False, "code": "invalid_args", "message": "enabled 必须为布尔"}
    config = db.get(ImageProviderConfig, provider_id)
    if config is None:
        return {"ok": False, "code": "provider_not_found", "message": "图片服务商不存在"}
    return _proposal(
        "toggle_provider",
        {"provider_id": provider_id, "name": config.name, "from": config.enabled, "to": enabled},
        ("将启用图片服务商（改图路径恢复可用）" if enabled else "将停用图片服务商（依赖它的改图路径将不可用）"),
    )


def edit_config_draft(db: Session, user: Any, args: dict) -> dict:
    try:
        type_id = int(args.get("type_id"))
    except (TypeError, ValueError):
        return {"ok": False, "code": "invalid_args", "message": "缺少 type_id"}
    patch = args.get("config") if isinstance(args.get("config"), dict) else None
    if not patch:
        return {"ok": False, "code": "invalid_args", "message": "缺少 config（patch 对象）"}
    gt = db.get(GenerationType, type_id)
    if gt is None or gt.deleted_at is not None:
        return {"ok": False, "code": "type_not_found", "message": "生成类型不存在"}
    draft = config_service.get_or_create_draft(db, gt, user.id)
    merged = {**(draft.config or {}), **patch}
    return _proposal(
        "edit_config_draft",
        {"type_id": type_id, "draft_version_id": draft.id, "applied_keys": sorted(patch)},
        f"将把 {len(patch)} 个配置键写入「{gt.name}」草稿（不立即生效），请确认",
    )


def edit_settings(db: Session, user: Any, args: dict) -> dict:
    key = str(args.get("key") or "")
    if not key:
        return {"ok": False, "code": "invalid_args", "message": "缺少 key"}
    low = key.lower()
    if not key.startswith(_SETTING_ALLOWED_PREFIXES):
        return {"ok": False, "code": "forbidden_settings", "message": "该键不在白名单内（仅 select_options.*/ui.*/assistant.*）"}
    if any(mark in low for mark in _SETTING_FORBIDDEN_MARKS):
        return {"ok": False, "code": "forbidden_settings", "message": "密钥类键不允许修改"}
    return _proposal("edit_settings", {"key": key, "value": args.get("value")}, f"将更新系统设置「{key}」，请确认")


# ------------------------------------------------------------------ 执行器（confirm 时运行：(db, action) -> dict）

def _exec_cancel_tasks(db: Session, action: Any) -> dict:
    ids = _limit_ids(_args(action).get("task_ids"), 8)
    cancelled, failed = [], []
    for tid in ids:
        t = db.get(Task, tid)
        if t is None:
            failed.append({"task_id": tid, "reason": "任务不存在"}); continue
        if t.user_id != action.owner_id and _role(db, action.owner_id) != "admin":
            failed.append({"task_id": tid, "reason": "无权操作"}); continue
        if t.status not in ACTIVE_STATUSES:
            failed.append({"task_id": tid, "reason": "当前状态不能取消"}); continue
        task_service.cancel(db, t)
        cancelled.append(tid)
    return {"cancelled": cancelled, "failed": failed}


def _exec_retry_tasks(db: Session, action: Any) -> dict:
    ids = _limit_ids(_args(action).get("task_ids"), 8)
    retried, failed = [], []
    for tid in ids:
        t = db.get(Task, tid)
        if t is None:
            failed.append({"task_id": tid, "reason": "任务不存在"}); continue
        if t.user_id != action.owner_id and _role(db, action.owner_id) != "admin":
            failed.append({"task_id": tid, "reason": "无权操作"}); continue
        if t.status not in RETRYABLE_STATUSES:
            failed.append({"task_id": tid, "reason": "仅失败或已取消任务可以重试"}); continue
        task_service.retry(db, t)
        retried.append(tid)
    return {"retried": retried, "failed": failed}


def _exec_regenerate_task(db: Session, action: Any) -> dict:
    args = _args(action)
    try:
        tid = int(args.get("task_id"))
    except (TypeError, ValueError):
        raise ValueError("缺少 task_id")
    t = db.get(Task, tid)
    if t is None:
        raise ValueError(f"任务 {tid} 不存在")
    if t.user_id != action.owner_id and _role(db, action.owner_id) != "admin":
        raise ValueError("无权操作该任务")
    new_task = task_service.regenerate(db, t)
    return {"new_task_id": new_task.id, "source_task_id": t.id}


def _exec_delete_resources(db: Session, action: Any) -> dict:
    # 红线：只入回收站（soft delete），绝不物理删除（batch-purge 语义禁止）。
    ids = _limit_ids(_args(action).get("resource_ids"), 10)
    deleted, failed = [], []
    for rid in ids:
        r = db.get(Resource, rid)
        if r is None or r.deleted_at is not None:
            failed.append({"resource_id": rid, "reason": "不存在或已删除"}); continue
        if r.owner_id != action.owner_id and _role(db, action.owner_id) != "admin":
            failed.append({"resource_id": rid, "reason": "无权删除"}); continue
        now = datetime.now(timezone.utc)
        r.deleted_at = now if now.tzinfo is None else now.replace(tzinfo=None)
        deleted.append(rid)
    if deleted:
        db.commit()
    return {"deleted": deleted, "failed": failed}


def _exec_test_workflow(db: Session, action: Any) -> dict:
    args = _args(action)
    from app.services import workflow_service

    try:
        vid = int(args.get("version_id")); node_id = int(args.get("node_id"))
    except (TypeError, ValueError):
        raise ValueError("需要 version_id / node_id")
    params = args.get("params") if isinstance(args.get("params"), dict) else {}
    try:
        result = asyncio.run(workflow_service.test_execute(db, vid, node_id, params, action.owner_id))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"节点执行失败：{exc}")
    text = json.dumps(result, ensure_ascii=False, default=str) if not isinstance(result, dict) else json.dumps(result, ensure_ascii=False, default=str)
    return {"result": json.loads(text) if len(text) < 2048 else text[:2048]}


def _type_and_draft(db: Session, action: Any) -> tuple[GenerationType, GenerationTypeConfigVersion]:
    args = _args(action)
    try:
        type_id = int(args.get("type_id"))
    except (TypeError, ValueError):
        raise ValueError("缺少 type_id")
    gt = db.get(GenerationType, type_id)
    if gt is None or gt.deleted_at is not None:
        raise ValueError("生成类型不存在")
    return gt, config_service.get_or_create_draft(db, gt, action.owner_id)


def _exec_publish_config(db: Session, action: Any) -> dict:
    gt, draft = _type_and_draft(db, action)
    if draft.status != "draft":
        raise ValueError("该类型当前没有待发布草稿")
    published = config_service.publish_draft(db, gt, draft, action.owner_id)
    return {"type_id": gt.id, "published_version_id": published.id, "version": published.version}


def _exec_rollback_config(db: Session, action: Any) -> dict:
    args = _args(action)
    try:
        type_id = int(args.get("type_id")); source_version_id = int(args.get("source_version_id"))
    except (TypeError, ValueError):
        raise ValueError("需要 type_id 与 source_version_id")
    gt = db.get(GenerationType, type_id)
    if gt is None:
        raise ValueError("生成类型不存在")
    source = config_service.get_version(db, type_id, source_version_id)
    if source is None:
        raise ValueError("配置版本不存在")
    rolled = config_service.rollback(db, gt, source, action.owner_id)
    return {"type_id": gt.id, "version_id": rolled.id, "source_version_id": source.id}


def _exec_toggle_provider(db: Session, action: Any) -> dict:
    args = _args(action)
    try:
        provider_id = int(args.get("provider_id"))
    except (TypeError, ValueError):
        raise ValueError("缺少 provider_id")
    enabled = args.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("enabled 必须为布尔")
    config = db.get(ImageProviderConfig, provider_id)
    if config is None:
        raise ValueError("图片服务商不存在")
    config.enabled = enabled
    db.commit()
    db.refresh(config)
    return {"provider_id": config.id, "name": config.name, "enabled": config.enabled}


def _exec_edit_config_draft(db: Session, action: Any) -> dict:
    args = _args(action)
    patch = args.get("config") if isinstance(args.get("config"), dict) else None
    if not patch:
        raise ValueError("缺少 config")
    gt, draft = _type_and_draft(db, action)
    merged = {**(draft.config or {}), **patch}
    saved = config_service.save_draft(db, gt, merged, action.owner_id)
    return {"type_id": gt.id, "draft_version_id": saved.id, "applied_keys": sorted(patch)}


def _exec_edit_settings(db: Session, action: Any) -> dict:
    args = _args(action)
    key = str(args.get("key") or "")
    low = key.lower()
    if not key.startswith(_SETTING_ALLOWED_PREFIXES) or any(m in low for m in _SETTING_FORBIDDEN_MARKS):
        raise ValueError("该键不在白名单内")
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=args.get("value")))
    else:
        row.value = args.get("value")
    db.commit()
    return {"key": key}


# Admin 工具（仅 admin 角色注册；list 类直返，save 类走提案）

def list_users(db: Session, user: Any, args: dict) -> dict:
    rows = db.query(User).order_by(User.id).all()
    data = [{"id": u.id, "username": u.username, "role": u.role, "status": u.status} for u in rows[:20]]
    return {"ok": True, "total": len(rows), "data": data}


def save_user(db: Session, user: Any, args: dict) -> dict:
    uid = args.get("user_id")
    username = str(args.get("username") or "")
    target = None
    if uid:
        target = db.get(User, int(uid))
    elif username:
        target = db.query(User).filter(User.username == username).first()
    if target is None:
        return {"ok": False, "code": "user_not_found", "message": "用户不存在（助手不支持创建用户，请走管理页）"}
    role = args.get("role") or target.role
    status = args.get("status") or target.status
    if role not in ("user", "admin"):
        return {"ok": False, "code": "invalid_args", "message": "role 仅支持 user/admin"}
    if status not in ("active", "disabled"):
        return {"ok": False, "code": "invalid_args", "message": "status 仅支持 active/disabled"}
    return _proposal("save_user", {"user_id": target.id, "username": target.username, "role": role, "status": status},
                     f"将把用户「{target.username}」角色改为 {role}、状态改为 {status}，请确认")


def _exec_save_user(db: Session, action: Any) -> dict:
    args = _args(action)
    target = db.get(User, int(args.get("user_id")))
    if target is None:
        raise ValueError("用户不存在")
    role = args.get("role") or target.role
    status = args.get("status") or target.status
    if role not in ("user", "admin") or status not in ("active", "disabled"):
        raise ValueError("参数不合法")
    target.role = role
    target.status = status
    db.commit()
    db.refresh(target)
    return {"user_id": target.id, "role": target.role, "status": target.status}


def search_audit_logs(db: Session, user: Any, args: dict) -> dict:
    try:
        limit = max(1, min(int(args.get("limit") or 10), 10))
    except (TypeError, ValueError):
        limit = 10
    action = str(args.get("action") or "") or None
    user_id = None
    if args.get("user_id"):
        try:
            user_id = int(args["user_id"])
        except (TypeError, ValueError):
            user_id = None
    since_days = args.get("since_days")
    q = db.query(AuditLog)
    if user_id:
        q = q.filter(AuditLog.user_id == user_id)
    if action:
        q = q.filter(AuditLog.action.contains(action))
    rows = q.order_by(AuditLog.id.desc()).limit(limit).all()
    if since_days:
        try:
            horizon = datetime.now(timezone.utc) - timedelta(days=int(since_days))
            rows = [r for r in rows if r.created_at and r.created_at >= horizon.replace(tzinfo=None)]
        except (TypeError, ValueError):
            pass
    data = [
        {"id": r.id, "action": r.action, "target_type": r.target_type, "target_id": r.target_id,
         "created_at": r.created_at.isoformat() if r.created_at else None}
        for r in rows
    ]
    return {"ok": True, "total": len(data), "data": data}


def resubmit_task(db: Session, user: Any, args: dict) -> dict:
    try:
        tid = int(args.get("task_id"))
    except (TypeError, ValueError):
        return {"ok": False, "code": "invalid_args", "message": "缺少 task_id"}
    t = db.get(Task, tid)
    if t is None:
        return {"ok": False, "code": "task_not_found", "message": "任务不存在"}
    if t.status not in RETRYABLE_STATUSES:
        return {"ok": False, "code": "bad_state", "message": "只有失败或取消任务可以重新提交"}
    return _proposal("resubmit_task", {"task_id": tid}, f"将把任务 #{tid} 重新提交调度，请确认")


def _exec_resubmit_task(db: Session, action: Any) -> dict:
    args = _args(action)
    t = db.get(Task, int(args.get("task_id")))
    if t is None:
        raise ValueError("任务不存在")
    if t.status not in RETRYABLE_STATUSES:
        raise ValueError("只有失败或取消任务可以重新提交")
    task_service.retry(db, t)
    return {"task_id": t.id, "status": t.status}


def list_providers(db: Session, user: Any, args: dict) -> dict:
    rows = db.query(AIProviderConfig).order_by(AIProviderConfig.is_default.desc(), AIProviderConfig.id).all()
    data = [
        {"id": p.id, "name": p.name, "provider": p.provider, "model": p.model,
         "base_url": p.base_url, "enabled": p.enabled, "is_default": p.is_default}
        for p in rows[:10]
    ]
    return {"ok": True, "total": len(rows), "data": data}


def _role(db: Session, user_id: int) -> str:
    row = db.get(User, user_id)
    return getattr(row, "role", "") or ""


EXECUTORS: dict[str, Callable[[Session, Any], dict]] = {
    "cancel_tasks": _exec_cancel_tasks,
    "retry_tasks": _exec_retry_tasks,
    "regenerate_task": _exec_regenerate_task,
    "delete_resources": _exec_delete_resources,
    "test_workflow": _exec_test_workflow,
    "publish_config": _exec_publish_config,
    "rollback_config": _exec_rollback_config,
    "toggle_provider": _exec_toggle_provider,
    "edit_config_draft": _exec_edit_config_draft,
    "edit_settings": _exec_edit_settings,
    "save_user": _exec_save_user,
    "resubmit_task": _exec_resubmit_task,
}


def execute_confirmed(db: Session, action: Any) -> dict:
    """actions.confirm_action 的 L3/Admin 执行分派。异常统一转 ValueError 语义。"""
    executor = EXECUTORS.get(str(action.action_type))
    if executor is None:
        raise ValueError(f"不支持的动作类型：{action.action_type}")
    return executor(db, action)
