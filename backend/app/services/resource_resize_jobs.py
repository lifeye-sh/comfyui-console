"""Asynchronous background job runner for batch image resizing."""
from __future__ import annotations

import logging
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

from app.models import Resource
from app.schemas.schemas import ResourceOut
from app.services import resource_service
from app.storage.local_fs import get_storage

logger = logging.getLogger(__name__)

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="batch-resize")
_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_MAX_KEEP_JOBS = 120


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prune_old_jobs_locked() -> None:
    if len(_jobs) <= _MAX_KEEP_JOBS:
        return
    finished_keys = [
        k
        for k, v in _jobs.items()
        if v.get("status") in ("completed", "failed")
    ]
    for key in finished_keys[: max(0, len(_jobs) - _MAX_KEEP_JOBS)]:
        _jobs.pop(key, None)


def _snapshot_job(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "mode": job["mode"],
        "total": job["total"],
        "processed": job["processed"],
        "progress": job["progress"],
        "error": job["error"],
        "created": list(job["created"]),
        "failed": list(job["failed"]),
        "created_at": job["created_at"],
        "finished_at": job["finished_at"],
    }


def start_batch_resize_job(
    user_id: int,
    is_admin: bool,
    resource_ids: list[int],
    mode: str,
    *,
    scale_percent: float | None = None,
    width: int | None = None,
    height: int | None = None,
    max_edge: int | None = None,
) -> dict[str, Any]:
    resource_service.validate_resize_params(
        mode,
        scale_percent=scale_percent,
        width=width,
        height=height,
        max_edge=max_edge,
    )
    unique_ids = list(dict.fromkeys(int(x) for x in resource_ids))
    job_id = uuid.uuid4().hex[:16]
    job = {
        "job_id": job_id,
        "owner_id": user_id,
        "status": "queued",
        "mode": mode,
        "total": len(unique_ids),
        "processed": 0,
        "progress": 0 if unique_ids else 100,
        "error": None,
        "created": [],
        "failed": [],
        "created_at": _now_iso(),
        "finished_at": None,
    }
    with _lock:
        _prune_old_jobs_locked()
        _jobs[job_id] = job
        snap = _snapshot_job(job)

    _executor.submit(
        _run_resize_job,
        job_id,
        user_id,
        is_admin,
        unique_ids,
        mode,
        scale_percent,
        width,
        height,
        max_edge,
    )
    return snap


def get_batch_resize_job(job_id: str, user_id: int, is_admin: bool) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        if not is_admin and job["owner_id"] != user_id:
            return None
        return _snapshot_job(job)


def _mark_item_result(
    job_id: str,
    *,
    created_item: dict[str, Any] | None = None,
    failed_item: dict[str, Any] | None = None,
) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        if created_item is not None:
            job["created"].append(created_item)
        if failed_item is not None:
            job["failed"].append(failed_item)
        job["processed"] += 1
        total = max(1, job["total"])
        job["progress"] = min(99, int(round(job["processed"] * 100 / total)))


def _resize_to_payload(
    src_path: str,
    mode: str,
    scale_percent: float | None,
    width: int | None,
    height: int | None,
    max_edge: int | None,
) -> tuple[bytes, int, int, str, str]:
    return resource_service.build_resized_image(
        src_path,
        mode,
        scale_percent=scale_percent,
        width=width,
        height=height,
        max_edge=max_edge,
    )


def _run_resize_job(
    job_id: str,
    user_id: int,
    is_admin: bool,
    resource_ids: list[int],
    mode: str,
    scale_percent: float | None,
    width: int | None,
    height: int | None,
    max_edge: int | None,
) -> None:
    from app.db import SessionLocal

    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        job["status"] = "running"

    db = SessionLocal()
    storage = get_storage()
    try:
        work_items: list[tuple[Resource, str]] = []
        for rid in resource_ids:
            resource = resource_service.get(db, rid)
            if not resource or resource.deleted_at is not None:
                _mark_item_result(job_id, failed_item={"resource_id": rid, "reason": "资源不存在或已删除"})
                continue
            if resource.owner_id != user_id and not is_admin:
                _mark_item_result(job_id, failed_item={"resource_id": rid, "reason": "无权访问"})
                continue
            if resource.media_type != "image":
                _mark_item_result(job_id, failed_item={"resource_id": rid, "reason": "不是图片"})
                continue
            if not storage.exists(resource.storage_key):
                _mark_item_result(job_id, failed_item={"resource_id": rid, "reason": "原始图片文件不存在"})
                continue
            work_items.append((resource, storage.abs_path(resource.storage_key)))

        if work_items:
            workers = min(4, len(work_items))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="resize-cpu") as pool:
                future_map = {
                    pool.submit(
                        _resize_to_payload,
                        abs_path,
                        mode,
                        scale_percent,
                        width,
                        height,
                        max_edge,
                    ): res
                    for res, abs_path in work_items
                }
                for fut in as_completed(future_map):
                    src_res = future_map[fut]
                    try:
                        data, out_w, out_h, extension, mime = fut.result()
                        derived = resource_service._save_derived_image_resource(
                            db,
                            src_res,
                            data,
                            out_w,
                            out_h,
                            extension,
                            mime,
                            f"scale_{out_w}x{out_h}",
                            {"source_image": src_res.id, "resize_mode": mode, "target_size": [out_w, out_h]},
                        )
                        out_dict = ResourceOut.model_validate(derived).model_dump(mode="json")
                        _mark_item_result(job_id, created_item=out_dict)
                    except (ValueError, OSError) as exc:
                        _mark_item_result(job_id, failed_item={"resource_id": src_res.id, "reason": str(exc) or "缩放失败"})
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("async batch resize failed resource=%s: %s", src_res.id, exc)
                        _mark_item_result(job_id, failed_item={"resource_id": src_res.id, "reason": "缩放失败"})

        with _lock:
            job = _jobs.get(job_id)
            if job:
                job["status"] = "completed"
                job["progress"] = 100
                job["finished_at"] = _now_iso()
    except Exception as exc:  # noqa: BLE001
        logger.exception("async batch resize job=%s crashed: %s", job_id, exc)
        with _lock:
            job = _jobs.get(job_id)
            if job:
                job["status"] = "failed"
                job["error"] = str(exc) or "批量缩放后台任务失败"
                job["finished_at"] = _now_iso()
    finally:
        db.close()
