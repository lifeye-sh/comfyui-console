"""首页系统 Dashboard 聚合统计。"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import GenerationType, Node, Resource, Task, Workflow


ACTIVE_TASK_STATUSES = ("PENDING", "DISPATCHING", "QUEUED", "RUNNING", "FINALIZING")


def get_summary(db: Session, user_id: int | None = None) -> dict:
    now = datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    trend_start = today - timedelta(days=6)

    nodes = db.query(Node).order_by(Node.id).all()
    task_query = db.query(Task)
    resource_query = db.query(Resource).filter(Resource.deleted_at.is_(None))
    if user_id is not None:
        task_query = task_query.filter(Task.user_id == user_id)
        resource_query = resource_query.filter(Resource.owner_id == user_id)

    # 轻投影一次拉出近 7 日任务的 (created_at, status)，不加载 params JSON 大字段，同时计算今日与 7 日趋势
    trend_rows = (
        task_query
        .filter(Task.created_at >= trend_start)
        .with_entities(Task.created_at, Task.status)
        .all()
    )
    trend_by_day: dict[str, Counter] = {
        (trend_start + timedelta(days=index)).date().isoformat(): Counter()
        for index in range(7)
    }
    task_status_counts: Counter = Counter()
    today_count = 0
    for created_at, task_status in trend_rows:
        if created_at is None:
            continue
        day = created_at.date().isoformat()
        if day in trend_by_day:
            trend_by_day[day][task_status] += 1
        if created_at >= today:
            task_status_counts[task_status] += 1
            today_count += 1

    active_task_count = task_query.filter(Task.status.in_(ACTIVE_TASK_STATUSES)).count()
    completed = task_status_counts["SUCCESS"] + task_status_counts["FAILED"]

    # SQL GROUP BY 聚合素材数量，避免拉全表入 Python 及二次 count()
    resource_rows = (
        resource_query
        .with_entities(Resource.media_type, func.count(Resource.id))
        .group_by(Resource.media_type)
        .all()
    )
    resource_counts: Counter = Counter({media_type: int(cnt) for media_type, cnt in resource_rows})
    resource_total = sum(resource_counts.values())

    gen_type_rows = (
        db.query(GenerationType.id, GenerationType.name, GenerationType.default_workflow_id)
        .filter(GenerationType.enabled.is_(True))
        .all()
    )
    workflow_total = db.query(func.count(Workflow.id)).filter(Workflow.status == "active").scalar() or 0

    type_names = {gt_id: gt_name for gt_id, gt_name, _ in gen_type_rows}
    recent_tasks = task_query.order_by(Task.id.desc()).limit(8).all()

    return {
        "generated_at": now.isoformat(),
        "tasks": {
            "total": task_query.count(),
            "today": today_count,
            "active": active_task_count,
            "success": task_status_counts["SUCCESS"],
            "failed": task_status_counts["FAILED"],
            "success_rate": round(task_status_counts["SUCCESS"] * 100 / completed, 1) if completed else 0,
            "status_counts": dict(task_status_counts),
        },
        "nodes": {
            "total": len(nodes),
            "online": sum(node.status == "online" for node in nodes),
            "capacity": sum(node.max_concurrent for node in nodes),
            "items": [
                {
                    "id": node.id,
                    "name": node.name,
                    "status": node.status,
                    "max_concurrent": node.max_concurrent,
                    "last_seen_at": node.last_seen_at,
                }
                for node in nodes
            ],
        },
        "resources": {
            "total": resource_total,
            "image": resource_counts["image"],
            "video": resource_counts["video"],
            "audio": resource_counts["audio"],
        },
        "workflows": {
            "total": int(workflow_total),
            "generation_types": len(gen_type_rows),
            "configured_types": sum(default_wf_id is not None for _, _, default_wf_id in gen_type_rows),
        },
        "trend": [
            {
                "date": day,
                "total": sum(counts.values()),
                "success": counts["SUCCESS"],
                "failed": counts["FAILED"],
            }
            for day, counts in trend_by_day.items()
        ],
        "recent_tasks": [
            {
                "id": task.id,
                "status": task.status,
                "generation_type_name": type_names.get(task.generation_type_id, "未分类"),
                "prompt": str((task.params or {}).get("prompt") or (task.params or {}).get("text") or ""),
                "created_at": task.created_at,
            }
            for task in recent_tasks
        ],
    }
