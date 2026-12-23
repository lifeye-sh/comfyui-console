"""资源路由 /api/v1/resources。"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import FileResponse

from app.core.deps import CurrentUser, DBSession, MediaUser
from app.models import Batch, GenerationType, Resource, Task, TaskResource
from app.services import resource_resize_jobs, resource_service
from app.storage.local_fs import get_storage
from app.storage.range_response import build_range_file_response, build_static_file_response
from app.schemas.schemas import ResourceOut, ResourcePatchIn
from pydantic import BaseModel

router = APIRouter(prefix="/resources", tags=["resources"])


class ResourceMoveIn(BaseModel):
    folder_id: int | None = None


class ResourceBatchMoveIn(BaseModel):
    resource_ids: list[int]
    folder_id: int | None = None


class ResourceBatchCropIn(BaseModel):
    resource_ids: list[int]
    aspect_ratio: str


class ResourceBatchCropOut(BaseModel):
    created: list[ResourceOut]
    failed: list[dict]


class ResourceBatchResizeIn(BaseModel):
    resource_ids: list[int]
    mode: str = "scale"
    scale_percent: float | None = None
    width: int | None = None
    height: int | None = None
    max_edge: int | None = None


class ResourceBatchResizeJobOut(BaseModel):
    job_id: str
    status: str
    mode: str
    total: int
    processed: int
    progress: int
    error: str | None = None
    created: list[ResourceOut] = []
    failed: list[dict] = []
    created_at: str
    finished_at: str | None = None


class PurgeMissingPreview(BaseModel):
    confirm: bool = False


@router.get("/missing/scan")
def scan_missing(user: CurrentUser, db: DBSession, page: int = 1, page_size: int = 50) -> dict:
    """失效资源预览：主文件已丢失的活动素材（dry-run，不删任何东西）。"""
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "仅管理员可扫描失效资源")
    items = resource_service.scan_missing_resources(db, limit=page_size, offset=(page - 1) * page_size)
    return items


@router.post("/missing/purge")
def purge_missing(body: PurgeMissingPreview, user: CurrentUser, db: DBSession) -> dict:
    """清理失效资源：主文件已丢失的记录移除；仍被镜头版本引用的转入回收站。"""
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "仅管理员可清理失效资源")
    if not body.confirm:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "缺少 confirm=true 确认")
    return resource_service.purge_missing_resources(db)


@router.post("", response_model=ResourceOut, status_code=201)
async def upload(
    user: CurrentUser,
    db: DBSession,
    file: UploadFile = File(...),
    media_type: str = "image",
    direction: str = "input",
) -> ResourceOut:
    try:
        r = await resource_service.upload_resource(db, file, user.id, direction, media_type)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    return ResourceOut.model_validate(r)


@router.get("", response_model=list[ResourceOut])
def list_(
    response: Response,
    user: CurrentUser,
    db: DBSession,
    media_type: str | None = None,
    direction: str | None = None,
    keyword: str | None = None,
    limit: int = 50,
    offset: int = 0,
    folder_id: int | None = None,
) -> list[ResourceOut]:
    safe_limit = max(1, min(int(limit), 500))
    safe_offset = max(0, int(offset))
    items, total = resource_service.list_resources(
        db, user.id, media_type, direction, keyword, safe_limit, safe_offset, folder_id
    )
    response.headers["X-Total-Count"] = str(total)
    return [ResourceOut.model_validate(i) for i in items]


@router.get("/storage-summary")
def storage_summary(user: CurrentUser, db: DBSession) -> dict[str, int]:
    return resource_service.storage_summary(db, user.id)


@router.post("/batch-move")
def batch_move(body: ResourceBatchMoveIn, user: CurrentUser, db: DBSession) -> dict:
    try:
        from app.services import resource_folder_service
        return {"moved": resource_folder_service.move_resources(db, user.id, body.resource_ids, body.folder_id)}
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


def _run_batch_image_transform(
    db: DBSession,
    user,
    resource_ids: list[int],
    transform_fn,
    error_label: str,
) -> ResourceBatchCropOut:
    created: list[ResourceOut] = []
    failed: list[dict] = []
    for rid in dict.fromkeys(resource_ids):
        resource = resource_service.get(db, rid)
        if not resource or resource.deleted_at is not None:
            failed.append({"resource_id": rid, "reason": "资源不存在或已删除"})
            continue
        if resource.owner_id != user.id and user.role != "admin":
            failed.append({"resource_id": rid, "reason": "无权访问"})
            continue
        if resource.media_type != "image":
            failed.append({"resource_id": rid, "reason": "不是图片"})
            continue
        try:
            transformed = transform_fn(resource)
            created.append(ResourceOut.model_validate(transformed))
        except (ValueError, OSError) as exc:
            failed.append({"resource_id": rid, "reason": str(exc) or error_label})
        except Exception as exc:  # noqa: BLE001
            failed.append({"resource_id": rid, "reason": error_label})
            resource_service.logger.exception("%s resource=%s: %s", error_label, rid, exc)
    return ResourceBatchCropOut(created=created, failed=failed)


@router.post("/batch-crop", response_model=ResourceBatchCropOut)
def batch_crop(body: ResourceBatchCropIn, user: CurrentUser, db: DBSession) -> ResourceBatchCropOut:
    """Center-crop multiple images to one common ratio and preserve every source image."""
    if body.aspect_ratio not in resource_service.CROP_RATIOS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "不支持的图片比例")
    return _run_batch_image_transform(
        db,
        user,
        body.resource_ids,
        lambda resource: resource_service.crop_image_resource(db, resource, body.aspect_ratio),
        "裁剪失败",
    )


@router.post("/batch-resize", response_model=ResourceBatchCropOut)
def batch_resize(body: ResourceBatchResizeIn, user: CurrentUser, db: DBSession) -> ResourceBatchCropOut:
    """Resize multiple images by percentage, edge, or exact dimensions while preserving source files."""
    try:
        resource_service.validate_resize_params(
            body.mode,
            scale_percent=body.scale_percent,
            width=body.width,
            height=body.height,
            max_edge=body.max_edge,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    return _run_batch_image_transform(
        db,
        user,
        body.resource_ids,
        lambda resource: resource_service.resize_image_resource(
            db,
            resource,
            body.mode,
            scale_percent=body.scale_percent,
            width=body.width,
            height=body.height,
            max_edge=body.max_edge,
        ),
        "缩放失败",
    )


@router.post("/batch-resize-async", response_model=ResourceBatchResizeJobOut, status_code=202)
def batch_resize_async(body: ResourceBatchResizeIn, user: CurrentUser) -> ResourceBatchResizeJobOut:
    """Queue asynchronous batch image resizing so large batches never block HTTP requests or UI."""
    try:
        snap = resource_resize_jobs.start_batch_resize_job(
            user.id,
            user.role == "admin",
            body.resource_ids,
            body.mode,
            scale_percent=body.scale_percent,
            width=body.width,
            height=body.height,
            max_edge=body.max_edge,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    return ResourceBatchResizeJobOut(**snap)


@router.get("/batch-resize-jobs/{job_id}", response_model=ResourceBatchResizeJobOut)
def get_batch_resize_job(job_id: str, user: CurrentUser) -> ResourceBatchResizeJobOut:
    """Poll status and outputs of an asynchronous batch image resize job."""
    snap = resource_resize_jobs.get_batch_resize_job(job_id, user.id, user.role == "admin")
    if not snap:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "批量缩放任务不存在")
    return ResourceBatchResizeJobOut(**snap)


@router.get("/{rid}/generation-info")
def generation_info(rid: int, user: CurrentUser, db: DBSession) -> dict:
    r = resource_service.get(db, rid)
    if not r or r.deleted_at or (r.owner_id is not None and r.owner_id != getattr(user, "id", None)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    link = db.query(TaskResource).filter(
        TaskResource.resource_id == rid,
        TaskResource.role == "output",
    ).order_by(TaskResource.id.desc()).first()
    if not link:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "该素材不是任务生成文件")
    task = db.get(Task, link.task_id)
    if not task:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "来源任务不存在")
    generation_type = db.get(GenerationType, task.generation_type_id) if task.generation_type_id else None
    batch = db.get(Batch, task.batch_id)
    return {
        "task_id": task.id,
        "task_status": task.status,
        "batch_id": task.batch_id,
        "batch_name": batch.name if batch else None,
        "generation_type_id": task.generation_type_id,
        "generation_type_name": generation_type.name if generation_type else None,
        "generation_type_code": generation_type.code if generation_type else None,
        "workflow_version_id": task.workflow_version_id,
        "params": task.params or {},
        "created_at": task.created_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
    }


def _can_read_resource(db: DBSession, r: Resource | None, user) -> bool:
    if not r:
        return False
    if r.owner_id == getattr(user, "id", None) or getattr(user, "role", None) == "admin":
        return True
    from app.services.global_asset_service import is_resource_shared_in_global_assets

    return is_resource_shared_in_global_assets(db, r.id)


@router.get("/{rid}/file")
def get_file(rid: int, request: Request, user: MediaUser, db: DBSession):
    r = resource_service.get(db, rid)
    # 允许访问软删除资源（回收站预览）及全站共享资产库引用的资源
    if not _can_read_resource(db, r, user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    assert r is not None
    storage = get_storage()
    if not storage.exists(r.storage_key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源文件不存在")
    return build_range_file_response(
        storage.abs_path(r.storage_key),
        request,
        storage_root=getattr(storage, "root", None),
        media_type=r.mime,
        headers={
            "Cache-Control": "private, max-age=3600",
            "Referrer-Policy": "no-referrer",
        },
    )


@router.get("/{rid}/thumb")
def get_thumb(rid: int, user: MediaUser, db: DBSession):
    r = resource_service.get(db, rid)
    # 允许访问软删除资源（回收站预览）及全站共享资产库引用的资源
    if not _can_read_resource(db, r, user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    assert r is not None
    if not resource_service.ensure_thumbnail(db, r):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "缩略图不存在")
    storage = get_storage()
    return build_static_file_response(
        storage.abs_path(r.thumb_key),
        storage_root=getattr(storage, "root", None),
        media_type="image/jpeg",
        headers={
            "Cache-Control": "private, max-age=86400",
            "Referrer-Policy": "no-referrer",
        },
    )


@router.get("/{rid}/grid")
def get_grid_thumb(rid: int, user: MediaUser, db: DBSession):
    """列表网格专用小缩略图（384px）：比 /thumb（≤1024px）小 ~5 倍，列表页批量加载用。"""
    r = resource_service.get(db, rid)
    if not _can_read_resource(db, r, user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    assert r is not None
    if not resource_service.ensure_thumbnail(db, r):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "缩略图不存在")
    storage = get_storage()
    if not resource_service.ensure_grid_thumbnail(db, r):
        # 派生失败时降级回 HD thumb
        return build_static_file_response(
            storage.abs_path(r.thumb_key),
            storage_root=getattr(storage, "root", None),
            media_type="image/jpeg",
            headers={
                "Cache-Control": "private, max-age=86400",
                "Referrer-Policy": "no-referrer",
            },
        )
    return build_static_file_response(
        storage.abs_path(resource_service.grid_thumb_storage_key(r.storage_key)),
        storage_root=getattr(storage, "root", None),
        media_type="image/jpeg",
        headers={
            "Cache-Control": "private, max-age=86400",
            "Referrer-Policy": "no-referrer",
        },
    )


@router.patch("/{rid}", response_model=ResourceOut)
def patch(rid: int, body: ResourcePatchIn, user: CurrentUser, db: DBSession) -> ResourceOut:
    r = resource_service.get(db, rid)
    if not r or r.owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    if body.visibility:
        r.visibility = body.visibility
    db.commit()
    db.refresh(r)
    return ResourceOut.model_validate(r)


@router.post("/{rid}/move")
def move(rid: int, body: ResourceMoveIn, user: CurrentUser, db: DBSession) -> dict:
    try:
        from app.services import resource_folder_service
        return {"moved": resource_folder_service.move_resources(db, user.id, [rid], body.folder_id)}
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


@router.get("/{rid}", response_model=ResourceOut)
def get_one(rid: int, user: CurrentUser, db: DBSession) -> ResourceOut:
    r = resource_service.get(db, rid)
    if not r or r.deleted_at or not _can_read_resource(db, r, user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    resource_service.ensure_media_metadata(db, r)
    return ResourceOut.model_validate(r)


@router.delete("/{rid}", status_code=204, response_model=None)
def delete(rid: int, user: CurrentUser, db: DBSession) -> None:
    r = resource_service.get(db, rid)
    if not r or r.owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    resource_service.soft_delete(db, r)


# ---- 回收站 ----
@router.get("/recycle/list", response_model=list[ResourceOut])
def list_recycle(user: CurrentUser, db: DBSession) -> list[ResourceOut]:
    from app.models import Resource
    query = db.query(Resource).filter(Resource.deleted_at.is_not(None))
    if user.role != "admin":
        query = query.filter(Resource.owner_id == user.id)
    items = query.order_by(Resource.id.desc()).all()
    return [ResourceOut.model_validate(r) for r in items]


@router.post("/{rid}/restore", response_model=ResourceOut)
def restore(rid: int, user: CurrentUser, db: DBSession) -> ResourceOut:
    r = resource_service.get(db, rid)
    if not r:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    if r.owner_id != user.id and user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "无权恢复")
    r.deleted_at = None
    db.commit()
    db.refresh(r)
    return ResourceOut.model_validate(r)


@router.delete("/{rid}/permanent", status_code=204, response_model=None)
def permanent_delete(rid: int, user: CurrentUser, db: DBSession) -> None:
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "仅管理员可彻底删除")
    r = resource_service.get(db, rid)
    if not r:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    if r.deleted_at is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "素材不在回收站")
    outcome, reason = resource_service.permanently_delete_resource(db, r)
    if outcome == "restored":
        raise HTTPException(status.HTTP_409_CONFLICT, reason or "素材仍在使用，已自动恢复")

class BatchDeleteIn(BaseModel):
    resource_ids: list[int]
    force: bool = False


@router.post("/batch-delete", status_code=200)
def batch_delete(body: BatchDeleteIn, user: CurrentUser, db: DBSession) -> dict:
    """批量软删除素材：移入回收站。"""
    if not body.resource_ids:
        return {"deleted": 0, "failed": []}
    deleted = 0
    failed: list[dict] = []
    for rid in body.resource_ids:
        r = db.get(Resource, rid)
        if not r or r.deleted_at is not None:
            failed.append({"resource_id": rid, "reason": "不存在或已删除"})
            continue
        if r.owner_id != user.id and user.role != "admin":
            failed.append({"resource_id": rid, "reason": "无权删除"})
            continue
        r.deleted_at = datetime.now(timezone.utc)
        deleted += 1
    db.commit()
    return {"deleted": deleted, "failed": failed}


@router.post("/batch-purge", status_code=200)
def batch_purge(body: BatchDeleteIn, user: CurrentUser, db: DBSession) -> dict:
    """批量清理回收站；force=true 时无引用限制，一并清掉引用行。"""
    if not body.resource_ids:
        return {"deleted": 0, "restored": [], "failed": []}
    deleted = 0
    restored: list[dict] = []
    failed: list[dict] = []
    for rid in dict.fromkeys(body.resource_ids):
        r = db.get(Resource, rid)
        if not r:
            failed.append({"resource_id": rid, "reason": "不存在"})
            continue
        if r.owner_id != user.id and user.role != "admin":
            failed.append({"resource_id": rid, "reason": "无权删除"})
            continue
        if r.deleted_at is None:
            failed.append({"resource_id": rid, "reason": "不在回收站"})
            continue
        try:
            outcome, reason = resource_service.permanently_delete_resource(db, r, force=body.force)
            if outcome == "deleted":
                deleted += 1
            else:
                restored.append({"resource_id": rid, "reason": reason})
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            resource_service.logger.exception("永久删除素材失败 resource=%s: %s", rid, exc)
            failed.append({"resource_id": rid, "reason": "删除失败，请重试"})
    return {"deleted": deleted, "restored": restored, "failed": failed}


# ---- 参考视频抽帧 ----
@router.post("/{rid}/frames", response_model=list[ResourceOut])
def extract_frames(
    rid: int,
    user: CurrentUser,
    db: DBSession,
    timestamps: str = "",  # 逗号分隔的时间点（秒），如 "1.5,3.0,5.0"
    interval: float = 0,  # 间隔（秒），>0 时按间隔抽帧
) -> list[ResourceOut]:
    r = resource_service.get(db, rid)
    if not r or r.deleted_at:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    if r.owner_id != user.id and user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "无权访问")
    if r.media_type != "video":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "仅支持视频抽帧")
    import hashlib, os, shutil, subprocess as sp, tempfile
    storage = get_storage()
    if not storage.exists(r.storage_key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "视频源文件不存在")
    in_path = storage.abs_path(r.storage_key)
    source_id, source_filename = r.id, r.filename
    user_id = user.id
    # 归还数据库连接池后再执行耗时 FFmpeg 抽帧
    db.rollback()
    tmp_dir = tempfile.mkdtemp()
    try:
        tlist = []
        if interval > 0:
            probe = sp.run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", in_path],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            duration = float(probe.stdout.strip() or "0")
            t = 0.0
            while t < duration:
                tlist.append(t)
                t += interval
        elif timestamps:
            tlist = [float(x) for x in timestamps.split(",") if x.strip()]
        else:
            tlist = [1.0]

        extracted: list[tuple[int, float, bytes, str, str]] = []
        for i, t in enumerate(tlist):
            out_file = os.path.join(tmp_dir, f"frame_{i:04d}.jpg")
            sp.run(
                (
                    ["ffmpeg", "-y", "-sseof", str(t), "-i", in_path, "-frames:v", "1", "-q:v", "2", out_file]
                    if t < 0
                    else ["ffmpeg", "-y", "-ss", str(t), "-i", in_path, "-frames:v", "1", "-q:v", "2", out_file]
                ),
                capture_output=True,
                timeout=60,
            )
            if not os.path.exists(out_file):
                continue
            with open(out_file, "rb") as fh:
                frame_data = fh.read()
            sha = hashlib.sha256(frame_data).hexdigest()
            key = f"resources/frames/{sha[:16]}/frame_{i:04d}.jpg"
            storage.save_bytes(frame_data, key)
            extracted.append((i, t, frame_data, sha, key))

        from app.models import Resource as R
        from app.services.resource_folder_service import ensure_upload_folder
        upload_folder_id = ensure_upload_folder(db, user_id).id if extracted else None
        results: list[ResourceOut] = []
        for i, t, frame_data, sha, key in extracted:
            frame_r = R(
                owner_id=user_id,
                folder_id=upload_folder_id,
                media_type="image",
                direction="output",
                filename=f"{source_filename}_frame_{i:04d}.jpg",
                mime="image/jpeg",
                size=len(frame_data),
                sha256=sha,
                storage_key=key,
                visibility="private",
                meta={"source_video": source_id, "timestamp": t},
            )
            db.add(frame_r)
            db.flush()
            results.append(ResourceOut.model_validate(frame_r))
        db.commit()
        return results
    except sp.TimeoutExpired as exc:
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "视频抽帧超时") from exc
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---- 视频剪辑 ----

class VideoTrimIn(BaseModel):
    start: float = 0.0   # 开始时间（秒）
    end: float = 0.0     # 结束时间（秒），0 表示到结尾


@router.post("/{rid}/trim", response_model=ResourceOut)
def trim_video(rid: int, body: VideoTrimIn, user: CurrentUser, db: DBSession) -> ResourceOut:
    """剪辑视频：截取 [start, end] 时间段，保存为新视频素材。"""
    import hashlib, os, subprocess as sp, tempfile
    r = resource_service.get(db, rid)
    if not r or r.deleted_at:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "资源不存在")
    if r.owner_id != user.id and user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "无权访问")
    if r.media_type != "video":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "仅支持视频剪辑")
    storage = get_storage()
    if not storage.exists(r.storage_key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "视频源文件不存在")
    in_path = storage.abs_path(r.storage_key)
    source_id, source_filename = r.id, r.filename
    user_id = user.id
    # 归还数据库连接池后再执行耗时 FFmpeg 剪辑
    db.rollback()
    tmp_out = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4")
    tmp_out.close()
    try:
        cmd = ["ffmpeg", "-y", "-i", in_path]
        if body.start > 0:
            cmd += ["-ss", str(body.start)]
        if body.end > 0:
            cmd += ["-to", str(body.end)]
        cmd += ["-c", "copy", tmp_out.name]
        sp.run(cmd, capture_output=True, timeout=300)
        if not os.path.exists(tmp_out.name) or os.path.getsize(tmp_out.name) == 0:
            # -c copy 可能失败，回退到重编码
            cmd = ["ffmpeg", "-y", "-i", in_path]
            if body.start > 0:
                cmd += ["-ss", str(body.start)]
            if body.end > 0:
                cmd += ["-to", str(body.end)]
            cmd += ["-c:v", "libx264", "-c:a", "aac", "-preset", "fast", tmp_out.name]
            sp.run(cmd, capture_output=True, timeout=300)
        if not os.path.exists(tmp_out.name) or os.path.getsize(tmp_out.name) == 0:
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "视频剪辑失败")
        hasher = hashlib.sha256()
        with open(tmp_out.name, "rb") as fh:
            while chunk := fh.read(1024 * 1024):
                hasher.update(chunk)
        sha = hasher.hexdigest()
        out_size = os.path.getsize(tmp_out.name)
        stem = os.path.splitext(source_filename)[0]
        safe_name = f"{stem}_trim_{body.start:.1f}-{body.end:.1f}.mp4".replace("/", "_")
        key = f"resources/{datetime.now(timezone.utc):%Y-%m}/{sha[:16]}/{safe_name}"
        with open(tmp_out.name, "rb") as fh:
            storage.save_file(fh, key)
        # 探测元数据
        probe = sp.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", tmp_out.name],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        duration = float(probe.stdout.strip() or "0")
        # 生成缩略图
        thumb_key = None
        try:
            thumb_data = resource_service.build_video_thumbnail(tmp_out.name)
            thumb_key = resource_service.thumbnail_storage_key(key)
            storage.save_bytes(thumb_data, thumb_key)
        except Exception:
            pass
        from app.models import Resource as R
        from app.services.resource_folder_service import ensure_upload_folder
        new_r = R(
            owner_id=user_id,
            folder_id=ensure_upload_folder(db, user_id).id,
            media_type="video",
            direction="output",
            filename=safe_name,
            mime="video/mp4",
            size=out_size,
            sha256=sha,
            storage_key=key,
            thumb_key=thumb_key,
            duration=int(duration) if duration else None,
            visibility="private",
            meta={"source_video": source_id, "trim_start": body.start, "trim_end": body.end},
        )
        db.add(new_r)
        db.commit()
        db.refresh(new_r)
        return ResourceOut.model_validate(new_r)
    except sp.TimeoutExpired as exc:
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "视频剪辑超时") from exc
    finally:
        if os.path.exists(tmp_out.name):
            os.unlink(tmp_out.name)


# ---- 视频合并 ----

class VideoMergeIn(BaseModel):
    resource_ids: list[int]  # 按顺序合并


@router.post("/merge", response_model=ResourceOut)
def merge_videos(body: VideoMergeIn, user: CurrentUser, db: DBSession) -> ResourceOut:
    """合并多个视频：按顺序拼接，保存为新视频素材。"""
    import hashlib, os, shutil, subprocess as sp, tempfile
    from pathlib import Path
    if len(body.resource_ids) < 2:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "至少需要 2 个视频")
    storage = get_storage()
    source_specs: list[tuple[int, str]] = []
    for rid in body.resource_ids:
        r = resource_service.get(db, rid)
        if not r or r.deleted_at:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"资源 #{rid} 不存在")
        if r.media_type != "video":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"资源 #{rid} 不是视频")
        if not storage.exists(r.storage_key):
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"资源 #{rid} 文件不存在")
        source_specs.append((r.id, storage.abs_path(r.storage_key)))
    user_id = user.id
    # 归还数据库连接池后再执行耗时 FFmpeg 拼接
    db.rollback()
    tmp_dir = tempfile.mkdtemp()
    tmp_out = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4")
    tmp_out.close()
    try:
        # 直接引用本地源路径写入 concat 列表，避免大视频反复进内存与全量临时拷贝
        list_file = os.path.join(tmp_dir, "list.txt")
        with open(list_file, "w", encoding="utf-8") as f:
            for _rid, src_path in source_specs:
                escaped = Path(src_path).as_posix().replace("'", "'\\''")
                f.write(f"file '{escaped}'\n")
        # 尝试 concat demuxer（同编码格式时快速）
        sp.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file, "-c", "copy", tmp_out.name],
            capture_output=True, timeout=600,
        )
        if not os.path.exists(tmp_out.name) or os.path.getsize(tmp_out.name) == 0:
            # 回退到重编码
            sp.run(
                ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file,
                 "-c:v", "libx264", "-c:a", "aac", "-preset", "fast", tmp_out.name],
                capture_output=True, timeout=600,
            )
        if not os.path.exists(tmp_out.name) or os.path.getsize(tmp_out.name) == 0:
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "视频合并失败")
        hasher = hashlib.sha256()
        with open(tmp_out.name, "rb") as fh:
            while chunk := fh.read(1024 * 1024):
                hasher.update(chunk)
        sha = hasher.hexdigest()
        out_size = os.path.getsize(tmp_out.name)
        safe_name = f"merged_{sha[:8]}.mp4"
        key = f"resources/{datetime.now(timezone.utc):%Y-%m}/{sha[:16]}/{safe_name}"
        with open(tmp_out.name, "rb") as fh:
            storage.save_file(fh, key)
        probe = sp.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", tmp_out.name],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        duration = float(probe.stdout.strip() or "0")
        thumb_key = None
        try:
            thumb_data = resource_service.build_video_thumbnail(tmp_out.name)
            thumb_key = resource_service.thumbnail_storage_key(key)
            storage.save_bytes(thumb_data, thumb_key)
        except Exception:
            pass
        from app.models import Resource as R
        from app.services.resource_folder_service import ensure_upload_folder
        new_r = R(
            owner_id=user_id,
            folder_id=ensure_upload_folder(db, user_id).id,
            media_type="video",
            direction="output",
            filename=safe_name,
            mime="video/mp4",
            size=out_size,
            sha256=sha,
            storage_key=key,
            thumb_key=thumb_key,
            duration=int(duration) if duration else None,
            visibility="private",
            meta={"merged_from": [rid for rid, _ in source_specs]},
        )
        db.add(new_r)
        db.commit()
        db.refresh(new_r)
        return ResourceOut.model_validate(new_r)
    except sp.TimeoutExpired as exc:
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "视频合并超时") from exc
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if os.path.exists(tmp_out.name):
            os.unlink(tmp_out.name)
