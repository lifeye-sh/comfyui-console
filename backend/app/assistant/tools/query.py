"""AI 助手只读查询工具（L0，B 期）。

docs/v4-ai-assistant-product-plan.md §5.5「L0 只读」14 个工具：
每个 handler 第一约束是权限——非 admin 强制 owner 过滤；
输出裁剪到预算内（列表 ≤10 条、字段白名单），只给 URL 不给 storage_key。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import (
    AIProviderConfig,
    AIGenerationRecord,
    GenerationType,
    GenerationTypeConfigVersion,
    Node,
    Resource,
    Share,
    Task,
    TaskEvent,
    Workflow,
    WorkflowVersion,
)
from app.schemas.assistant import ToolResult

from app.services import generation_type_service, resource_service

THUMB_URL = "/api/v1/resources/{rid}/thumb"
TASK_OUTPUT_URL = "/v2/tasks"
BUDGET_LIMIT = 10


def _excerpt(value: str | None, cap: int = 240) -> str:
    text = (value or "").strip()
    return text if len(text) <= cap else text[: cap - 1] + "…"


def _active_since(days: int = 7) -> datetime:
    return datetime.now() - timedelta(days=days)


# ---------------------------------------------------------------- overview

def get_workspace_overview(db: Session, user: Any, args: dict) -> dict:
    """任务状态计数 + 今日生成 + 存储用量 + 节点健康；普通用户仅本人。"""
    from app.services.dashboard_service import get_summary

    admin = user.role == "admin"
    summary = get_summary(db, None if admin else user.id)
    tasks = summary.get("tasks", {})
    nodes_summary = summary.get("nodes", {})
    return ToolResult(
        ok=True,
        data={
            "scope": "全站" if admin else "本人",
            "tasks_total": tasks.get("total"),
            "today": tasks.get("today"),
            "active": tasks.get("active"),
            "failed": tasks.get("failed"),
            "success_rate": tasks.get("success_rate"),
            "resources_total": (summary.get("resources") or {}).get("total"),
            "nodes_online": f"{nodes_summary.get('online', 0)}/{nodes_summary.get('total', 0)}",
        },
    ).model_dump()


# ------------------------------------------------------- generation types

def list_generation_types(db: Session, user: Any, args: dict) -> dict:
    media_type = args.get("media_type")
    items = generation_type_service.list_types(db, media_type=media_type, enabled_only=True)
    return ToolResult(
        ok=True,
        total=len(items),
        data=[
            {"code": i.code, "name": i.name, "media_type": i.media_type, "enabled": i.enabled}
            for i in items
        ],
    ).model_dump()


def get_generation_capability(db: Session, user: Any, args: dict) -> dict:
    """参数列表 + 输入槽 + 输出媒体 + 是否支持 Gemini 执行；发布版 config 优先。"""
    code = (args.get("code") or "").strip()
    gt: GenerationType | None = generation_type_service.get_type_by_code(db, code)
    if gt is None or gt.deleted_at is not None:
        return ToolResult(ok=False, code="not_found", message=f"生成类型不存在：{code}").model_dump()

    from app.assistant.tools.generation import runtime_workflows

    selected = next((w for w in runtime_workflows(db, gt) if w["is_default"]), None)
    if selected:
        normalized = selected["parameters"]
    else:
        published = db.get(GenerationTypeConfigVersion, gt.published_config_version_id) if gt.published_config_version_id else None
        config = (published.config or {}) if published else {}
        normalized = config.get("parameters") or generation_type_service.normalize_param_template(
            config.get("param_template") or gt.param_template or [], gt.code)
    params = []
    for p in normalized:
        if not isinstance(p, dict):
            continue
        params.append(
            {
                "key": p.get("key"),
                "label": p.get("label") or p.get("key"),
                "type": p.get("type") or p.get("widget"),
                "required": bool(p.get("required")),
                "default": p.get("default"),
                "options": p.get("options") or (generation_type_service.get_select_options(db, p["options_from"])[:8]
                                                if p.get("options_from") else None),
            }
        )
    slots = [p["key"] for p in params if p.get("type") in {"image", "video", "audio"}]
    return ToolResult(
        ok=True,
        data={
            "code": gt.code,
            "name": gt.name,
            "media_type": gt.media_type,
            "workflow_version_id": selected["workflow_version_id"] if selected else None,
            "supports_gemini_execution": gt.code == "mixed",
            "slots": slots,
            "params": params,
        },
    ).model_dump()


# ------------------------------------------------------------- workflows

def list_workflows(db: Session, user: Any, args: dict) -> dict:
    code = args.get("code")
    media_type = args.get("media_type")
    q = db.query(Workflow).filter(Workflow.status == "active")
    if code:
        gt = generation_type_service.get_type_by_code(db, code)
        if gt is None:
            return ToolResult(ok=True, data=[], total=0).model_dump()
        q = q.filter(Workflow.generation_type_id == gt.id)
    if media_type:
        q = q.filter(Workflow.media_type == media_type)
    items = q.order_by(Workflow.id.desc()).all()
    data = []
    for w in items:
        version: WorkflowVersion | None = db.get(WorkflowVersion, w.current_version_id) if w.current_version_id else None
        param_keys: list[str] = []
        if version is not None and isinstance(version.param_schema, list):
            param_keys = [
                p.get("key") for p in version.param_schema if isinstance(p, dict) and p.get("key")
            ]
        data.append(
            {
                "workflow_id": w.id,
                "version_id": w.current_version_id,
                "name": w.name,
                "version": version.version if version else None,
                "param_keys": param_keys[:8],
            }
        )
        if len(data) >= BUDGET_LIMIT:
            break
    total = len(items)
    return ToolResult(ok=True, data=data, total=total, truncated=total > BUDGET_LIMIT).model_dump()


# ----------------------------------------------------------------- tasks

TASK_ACTIVE = ("PENDING", "DISPATCHING", "QUEUED", "RUNNING", "FINALIZING")


def list_tasks(db: Session, user: Any, args: dict) -> dict:
    from app.services import task_service

    status_ = args.get("status")
    keyword = args.get("keyword")
    media = args.get("media")
    since_days = args.get("since_days")
    limit = min(int(args.get("limit") or BUDGET_LIMIT), BUDGET_LIMIT)
    gt_id = None
    if media:
        gt = db.query(GenerationType).filter(GenerationType.media_type == media).first()
        gt_id = gt.id if gt else -1  # 不存在的媒体类型直接空结果
    created_from = _active_since(since_days) if since_days else None
    items, total = task_service.list_tasks(
        db,
        status_=status_,
        active=status_ == "active",
        created_from=created_from,
        generation_type_id=gt_id,
        keyword=keyword,
        limit=limit,
        user_id=user.id,  # 强制本人；admin 概览走 get_workspace_overview
    )
    data = [
        {
            "id": t.id,
            "status": t.status,
            "type_code": None,
            "progress": (t.params or {}).get("__progress__"),
            "error": _excerpt(t.error, 120),
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t in items
    ]
    return ToolResult(ok=True, data=data, total=total, truncated=total > len(items)).model_dump()


def get_task(db: Session, user: Any, args: dict) -> dict:
    task_id = args.get("task_id")
    t = db.get(Task, task_id) if task_id else None
    if t is None or (t.user_id != user.id and user.role != "admin"):
        return ToolResult(ok=False, code="forbidden", message="无权访问该任务").model_dump()
    gt = db.get(GenerationType, t.generation_type_id) if t.generation_type_id else None
    events = (
        db.query(TaskEvent)
        .filter(TaskEvent.task_id == t.id)
        .order_by(TaskEvent.id.desc())
        .limit(3)
        .all()
    )
    return ToolResult(
        ok=True,
        data={
            "id": t.id,
            "status": t.status,
            "type": gt.name if gt else None,
            "params_prompt": _excerpt((t.params or {}).get("prompt"), 200),
            "error": _excerpt(t.error, 200),
            "created_at": t.created_at.isoformat() if t.created_at else None,
            "finished_at": t.finished_at.isoformat() if t.finished_at else None,
            "recent_events": [
                {"type": e.type, "progress": e.progress, "at": e.created_at.isoformat() if e.created_at else None}
                for e in reversed(events)
            ],
            "outputs": _task_outputs(db, t.id),
        },
    ).model_dump()


def _task_outputs(db: Session, task_id: int) -> list[dict]:
    from app.models import TaskResource  # 局部 import 避免 models 循环

    rows = (
        db.query(Resource)
        .join(TaskResource, TaskResource.resource_id == Resource.id)
        .filter(TaskResource.task_id == task_id, TaskResource.role == "output", Resource.deleted_at.is_(None))
        .all()
    )
    return [
        {
            "resource_id": r.id,
            "filename": r.filename,
            "media_type": r.media_type,
            "thumb_url": THUMB_URL.format(rid=r.id),
        }
        for r in rows
    ]


# -------------------------------------------------------------- resources

def list_resources(db: Session, user: Any, args: dict) -> dict:
    media_type = args.get("media_type")
    keyword = args.get("keyword")
    folder_id = args.get("folder_id")
    since_days = args.get("since_days")
    limit = min(int(args.get("limit") or BUDGET_LIMIT), BUDGET_LIMIT)
    items, total = resource_service.list_resources(
        db,
        owner_id=user.id,
        media_type=media_type,
        keyword=keyword,
        folder_id=int(folder_id) if folder_id else None,
        limit=limit,
    )
    cut = [r for r in items if (not since_days or (r.created_at and r.created_at >= _active_since(since_days)))]
    data = []
    for r in cut:
        data.append(
            {
                "resource_id": r.id,
                "filename": r.filename,
                "media_type": r.media_type,
                "width": r.width,
                "height": r.height,
                "duration": r.duration,
                "thumb_url": THUMB_URL.format(rid=r.id),
            }
        )
        if len(data) >= BUDGET_LIMIT:
            break
    return ToolResult(ok=True, data=data, total=total, truncated=total > len(data)).model_dump()


def get_resource(db: Session, user: Any, args: dict) -> dict:
    rid = args.get("resource_id")
    r = db.get(Resource, rid) if rid else None
    if r is None or r.deleted_at is not None or (r.owner_id != user.id and user.role != "admin"):
        return ToolResult(ok=False, code="forbidden", message="无权访问该素材").model_dump()
    return ToolResult(
        ok=True,
        data={
            "resource_id": r.id,
            "filename": r.filename,
            "media_type": r.media_type,
            "direction": r.direction,
            "width": r.width,
            "height": r.height,
            "duration": r.duration,
            "size": r.size,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "thumb_url": THUMB_URL.format(rid=r.id),
            "file_url": f"/api/v1/resources/{r.id}/file",
        },
    ).model_dump()


def storage_usage(db: Session, user: Any, args: dict) -> dict:
    summary = resource_service.storage_summary(db, user.id)
    return ToolResult(ok=True, data=summary).model_dump()


# ---------------------------------------------------------------- prompts

def search_prompts(db: Session, user: Any, args: dict) -> dict:
    from app.services import prompt_service

    keyword = args.get("keyword")
    category = args.get("category")
    limit = min(int(args.get("limit") or BUDGET_LIMIT), BUDGET_LIMIT)
    from app.models import Prompt

    q = db.query(Prompt).filter((Prompt.visibility == "public") | (Prompt.owner_id == user.id))
    if keyword:
        q = q.filter(Prompt.name.contains(keyword) | Prompt.content.contains(keyword))
    if category:
        q = q.filter(Prompt.category_id == category)
    total = q.count()
    items = q.order_by(Prompt.id.desc()).limit(limit).all()
    return ToolResult(
        ok=True,
        total=total,
        truncated=total > limit,
        data=[
            {
                "id": p.id,
                "name": p.name,
                "excerpt": _excerpt(p.content, 120),
                "tags": p.tags or [],
            }
            for p in items
        ],
    ).model_dump()


# ------------------------------------------------------------- runtime

def get_runtime_status(db: Session, user: Any, args: dict) -> dict:
    from app.queue.dispatcher import dispatcher

    status = dispatcher.status()
    counts = status.get("tasks", {})
    return ToolResult(
        ok=True,
        data={
            "dispatcher_running": status.get("running"),
            "queue_depth": counts.get("PENDING", 0) + counts.get("QUEUED", 0) + counts.get("DISPATCHING", 0),
            "tasks_running": counts.get("RUNNING", 0),
            "gemini_active": (status.get("gemini") or {}).get("active", 0),
            "counters": status.get("counters", {}),
        },
    ).model_dump()


def list_nodes(db: Session, user: Any, args: dict) -> dict:
    """节点只读概览；不回 ws_url/base_url 内网细节。"""
    q = db.query(Node).order_by(Node.id).all()
    return ToolResult(
        ok=True,
        total=len(q),
        data=[
            {
                "id": n.id,
                "name": n.name,
                "status": n.status,
                "max_concurrent": n.max_concurrent,
                "health_error": _excerpt(n.health_error, 120),
            }
            for n in q
        ],
    ).model_dump()


def list_ai_records(db: Session, user: Any, args: dict) -> dict:
    q = db.query(AIGenerationRecord)
    if user.role != "admin":
        q = q.filter(AIGenerationRecord.owner_id == user.id)
    if args.get("operation"):
        q = q.filter(AIGenerationRecord.operation.contains(args["operation"]))
    total = q.count()
    items = q.order_by(AIGenerationRecord.id.desc()).limit(BUDGET_LIMIT).all()
    return ToolResult(
        ok=True,
        total=total,
        data=[
            {
                "id": a.id,
                "operation": a.operation,
                "status": a.status,
                "total_tokens": a.total_tokens,
                "duration_ms": a.duration_ms,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in items
        ],
    ).model_dump()


def list_provider_texts(db: Session, user: Any, args: dict) -> dict:
    """文本模型供应商状态（无密钥字段）。"""
    items = db.query(AIProviderConfig).order_by(AIProviderConfig.id).all()
    return ToolResult(
        ok=True,
        total=len(items),
        data=[
            {
                "id": i.id,
                "name": i.name,
                "provider": i.provider,
                "model": i.model,
                "enabled": i.enabled,
                "is_default": i.is_default,
            }
            for i in items
        ],
    ).model_dump()


def list_shares(db: Session, user: Any, args: dict) -> dict:
    q = db.query(Share)
    if user.role != "admin":
        q = q.filter(Share.created_by == user.id)
    total = q.count()
    items = q.order_by(Share.id.desc()).limit(BUDGET_LIMIT).all()
    return ToolResult(
        ok=True,
        total=total,
        data=[
            {
                "id": s.id,
                "resource_id": s.resource_id,
                "revoked": s.revoked_at is not None,
                "expires_at": s.expires_at.isoformat() if s.expires_at else None,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in items
        ],
    ).model_dump()


def get_config_draft(db: Session, user: Any, args: dict) -> dict:
    """类型当前发布配置摘要（登录即可读，与配置页查看同权）。"""
    type_id = args.get("type_id")
    gt = db.get(GenerationType, type_id) if type_id else None
    if gt is None:
        return ToolResult(ok=False, code="not_found", message="生成类型不存在").model_dump()
    version = db.get(GenerationTypeConfigVersion, gt.published_config_version_id) if gt.published_config_version_id else None
    config = version.config if version is not None else {}
    payload = config if isinstance(config, dict) else {}
    serialized = str(payload)
    truncated = len(serialized) > 2048
    return ToolResult(
        ok=True,
        truncated=truncated,
        data={
            "type_id": gt.id,
            "code": gt.code,
            "name": gt.name,
            "published_version_id": version.id if version else None,
            "config_preview": serialized[:2048],
        },
    ).model_dump()
