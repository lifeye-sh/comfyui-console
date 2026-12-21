"""资源服务：上传、去重、缩略图、列表、软删除。"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import subprocess
import threading
from datetime import datetime, timezone
from typing import Optional

from fastapi import UploadFile
from sqlalchemy import func, text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.models import Resource
from app.storage.local_fs import get_storage

logger = logging.getLogger(__name__)

# 按 resource_id 分片的进程内锁，防止并发冷请求对同一视频/图片重复拉起多个 ffmpeg/Pillow 任务。
_THUMB_STRIPE_LOCKS = [threading.Lock() for _ in range(64)]


def _thumb_lock(resource_id: int | None) -> threading.Lock:
    return _THUMB_STRIPE_LOCKS[int(resource_id or 0) % len(_THUMB_STRIPE_LOCKS)]

MAX_SIZE = 2 * 1024 * 1024 * 1024  # 2GB
UPLOAD_CHUNK_SIZE = 1024 * 1024
THUMBNAIL_SIZE = (1024, 1024)
THUMBNAIL_VERSION = "v2-hd"
GRID_VERSION = "v1-grid"
GRID_THUMBNAIL_SIZE = (384, 384)
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v", ".gif"}
AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac"}
CROP_RATIOS = {
    "1:1": (1, 1),
    "4:3": (4, 3),
    "3:4": (3, 4),
    "3:2": (3, 2),
    "2:3": (2, 3),
    "16:9": (16, 9),
    "9:16": (9, 16),
    "21:9": (21, 9),
}


def _sha256(data: bytes) -> str:
    h = hashlib.sha256()
    h.update(data)
    return h.hexdigest()


def thumbnail_storage_key(storage_key: str) -> str:
    """Return a deterministic thumbnail key for a stored image."""
    stem, _ = os.path.splitext(storage_key)
    return f"{stem}.thumb-{THUMBNAIL_VERSION}.jpg"


def grid_thumb_storage_key(storage_key: str) -> str:
    """列表网格用小缩略图 key（384px，比 HD thumb 小 ~5 倍）。"""
    stem, _ = os.path.splitext(storage_key)
    return f"{stem}.grid-{GRID_VERSION}.jpg"


def ensure_grid_thumbnail(db: Session, resource: Resource) -> bool:
    """确保列表网格小图存在；从已有 HD thumb 或原文件派生，不触碰原资源记录。"""
    from PIL import Image

    if resource.media_type not in ("image", "video") or not resource.thumb_key:
        return False
    storage = get_storage()
    grid_key = grid_thumb_storage_key(resource.storage_key)
    if storage.exists(grid_key):
        return True
    with _thumb_lock(resource.id):
        if storage.exists(grid_key):
            return True
        try:
            if storage.exists(resource.thumb_key):
                with Image.open(io.BytesIO(storage.read(resource.thumb_key))) as img:
                    thumb = img.copy()
            elif storage.exists(resource.storage_key):
                if resource.media_type == "video":
                    thumb_data = build_video_thumbnail(storage.abs_path(resource.storage_key))
                    thumb = Image.open(io.BytesIO(thumb_data))
                else:
                    thumb = Image.open(io.BytesIO(storage.read(resource.storage_key)))
            else:
                return False
            thumb.thumbnail(GRID_THUMBNAIL_SIZE)
            if thumb.mode not in ("RGB", "L"):
                thumb = thumb.convert("RGB")
            output = io.BytesIO()
            thumb.save(output, format="JPEG", quality=82, optimize=True, progressive=True)
            storage.save_bytes(output.getvalue(), grid_key)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("列表网格缩略图生成失败 resource=%s: %s", resource.id, exc)
            return False


def infer_media_type(filename: str, mime: str, fallback: str = "image") -> str:
    """Infer the real media type because some ComfyUI video nodes report files under `images`."""
    normalized_mime = (mime or "").lower()
    extension = os.path.splitext(filename or "")[1].lower()
    if normalized_mime.startswith("video/") or extension in VIDEO_EXTENSIONS:
        return "video"
    if normalized_mime.startswith("audio/") or extension in AUDIO_EXTENSIONS:
        return "audio"
    if normalized_mime.startswith("text/") or extension in {".txt", ".json", ".md", ".csv", ".xml", ".yaml", ".yml"}:
        return "text"
    if normalized_mime.startswith("image/"):
        return "image"
    return fallback


def repair_resource_media_types(db: Session) -> int:
    """Correct historical resources whose ComfyUI output bucket hid the real file type."""
    changed = 0
    for resource in db.query(Resource).filter(Resource.deleted_at.is_(None)).all():
        inferred = infer_media_type(resource.filename, resource.mime, resource.media_type)
        if inferred != resource.media_type:
            resource.media_type = inferred
            changed += 1
    if changed:
        db.commit()
    return changed


def build_image_thumbnail(data: bytes) -> tuple[bytes, int, int]:
    """Decode an image and return JPEG thumbnail bytes plus original dimensions."""
    import io

    return build_image_thumbnail_from_source(io.BytesIO(data))


def build_image_thumbnail_from_source(source: object) -> tuple[bytes, int, int]:
    """Decode an image source without requiring the original file in memory."""
    import io

    from PIL import Image

    with Image.open(source) as img:
        width, height = img.size
        thumb = img.copy()
        thumb.thumbnail(THUMBNAIL_SIZE)
        if thumb.mode not in ("RGB", "L"):
            thumb = thumb.convert("RGB")
        elif thumb.mode == "L":
            thumb = thumb.convert("RGB")
        output = io.BytesIO()
        thumb.save(output, format="JPEG", quality=90, optimize=True, progressive=True)
    return output.getvalue(), width, height


def centered_crop_box(width: int, height: int, aspect_ratio: str) -> tuple[int, int, int, int]:
    """Return the largest centered crop box matching a supported aspect ratio."""
    ratio = CROP_RATIOS.get(aspect_ratio)
    if not ratio:
        raise ValueError("不支持的图片比例")
    if width <= 0 or height <= 0:
        raise ValueError("图片尺寸无效")
    target = ratio[0] / ratio[1]
    current = width / height
    if current > target:
        crop_width = max(1, min(width, round(height * target)))
        left = (width - crop_width) // 2
        return left, 0, left + crop_width, height
    crop_height = max(1, min(height, round(width / target)))
    top = (height - crop_height) // 2
    return 0, top, width, top + crop_height


MAX_RESIZE_DIM = 8192
MAX_SCALE_PERCENT = 800.0
RESIZE_MODES = {"scale", "width", "height", "max_edge", "exact"}


def _encode_static_image(image, source_format: str) -> tuple[bytes, int, int, str, str]:
    """Encode a PIL image to PNG/JPEG/WEBP bytes preserving transparency where supported."""
    output_format = source_format if source_format in {"JPEG", "PNG", "WEBP"} else "PNG"
    extension = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[output_format]
    mime = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}[output_format]
    encoded = image
    if output_format == "JPEG" and encoded.mode not in {"RGB", "L"}:
        encoded = encoded.convert("RGB")
    output = io.BytesIO()
    save_options: dict[str, object] = {"format": output_format}
    if output_format == "JPEG":
        save_options.update(quality=95, optimize=True)
    elif output_format == "PNG":
        save_options.update(optimize=True)
    else:
        save_options.update(quality=95, method=6)
    encoded.save(output, **save_options)
    return output.getvalue(), encoded.width, encoded.height, extension, mime


def _save_derived_image_resource(
    db: Session,
    source: Resource,
    data: bytes,
    width: int,
    height: int,
    extension: str,
    mime: str,
    suffix: str,
    meta: dict,
) -> Resource:
    """Persist a derived image bytes payload alongside its source resource."""
    storage = get_storage()
    sha = _sha256(data)
    stem = os.path.splitext(os.path.basename(source.filename))[0][:180]
    filename = f"{stem}_{suffix}{extension}"
    key = f"resources/{datetime.now(timezone.utc):%Y-%m}/{sha[:16]}/{filename}"
    thumb_key = thumbnail_storage_key(key)
    saved_keys: list[str] = []
    try:
        storage.save_bytes(data, key)
        saved_keys.append(key)
        thumb_data, _, _ = build_image_thumbnail(data)
        storage.save_bytes(thumb_data, thumb_key)
        saved_keys.append(thumb_key)
        derived = Resource(
            owner_id=source.owner_id,
            folder_id=source.folder_id,
            media_type="image",
            direction="output",
            filename=filename,
            mime=mime,
            size=len(data),
            sha256=sha,
            storage_key=key,
            thumb_key=thumb_key,
            width=width,
            height=height,
            visibility=source.visibility,
            meta=meta,
        )
        db.add(derived)
        db.commit()
        db.refresh(derived)
        return derived
    except Exception:
        db.rollback()
        for saved_key in saved_keys:
            try:
                storage.delete(saved_key)
            except Exception:  # noqa: BLE001
                pass
        raise


def build_cropped_image(
    source: object, aspect_ratio: str
) -> tuple[bytes, int, int, str, str, tuple[int, int, int, int]]:
    """Center-crop one static image and return encoded bytes plus output metadata."""
    from PIL import Image, ImageOps

    with Image.open(source) as opened:
        if getattr(opened, "is_animated", False):
            raise ValueError("暂不支持动图裁剪")
        source_format = (opened.format or "PNG").upper()
        image = ImageOps.exif_transpose(opened)
        box = centered_crop_box(image.width, image.height, aspect_ratio)
        cropped = image.crop(box)
        data, w, h, ext, mime = _encode_static_image(cropped, source_format)
        return data, w, h, ext, mime, box


def crop_image_resource(db: Session, resource: Resource, aspect_ratio: str) -> Resource:
    """Create a cropped resource beside its source without modifying the original."""
    if resource.media_type != "image":
        raise ValueError("仅支持图片裁剪")
    storage = get_storage()
    if not storage.exists(resource.storage_key):
        raise ValueError("原始图片文件不存在")

    data, width, height, extension, mime, box = build_cropped_image(
        storage.abs_path(resource.storage_key), aspect_ratio
    )
    ratio_label = aspect_ratio.replace(":", "x")
    return _save_derived_image_resource(
        db,
        resource,
        data,
        width,
        height,
        extension,
        mime,
        f"crop_{ratio_label}",
        {"source_image": resource.id, "crop_ratio": aspect_ratio, "crop_box": list(box)},
    )


def validate_resize_params(
    mode: str,
    scale_percent: float | None = None,
    width: int | None = None,
    height: int | None = None,
    max_edge: int | None = None,
) -> None:
    """Validate resize mode and bounds upfront before processing resources."""
    if mode not in RESIZE_MODES:
        raise ValueError("不支持的缩放模式")
    if mode == "scale":
        if scale_percent is None or scale_percent < 1 or scale_percent > MAX_SCALE_PERCENT:
            raise ValueError(f"缩放比例必须在 1% ~ {int(MAX_SCALE_PERCENT)}% 之间")
    elif mode == "width":
        if width is None or width < 1 or width > MAX_RESIZE_DIM:
            raise ValueError(f"目标宽度必须在 1 ~ {MAX_RESIZE_DIM} 之间")
    elif mode == "height":
        if height is None or height < 1 or height > MAX_RESIZE_DIM:
            raise ValueError(f"目标高度必须在 1 ~ {MAX_RESIZE_DIM} 之间")
    elif mode == "max_edge":
        if max_edge is None or max_edge < 1 or max_edge > MAX_RESIZE_DIM:
            raise ValueError(f"最长边尺寸必须在 1 ~ {MAX_RESIZE_DIM} 之间")
    elif mode == "exact":
        if (
            width is None
            or height is None
            or width < 1
            or width > MAX_RESIZE_DIM
            or height < 1
            or height > MAX_RESIZE_DIM
        ):
            raise ValueError(f"目标宽高必须在 1 ~ {MAX_RESIZE_DIM} 之间")


def compute_resized_size(
    src_w: int,
    src_h: int,
    mode: str,
    scale_percent: float | None = None,
    width: int | None = None,
    height: int | None = None,
    max_edge: int | None = None,
) -> tuple[int, int]:
    """Compute target (width, height) pixels for a given resize mode."""
    if src_w <= 0 or src_h <= 0:
        raise ValueError("图片尺寸无效")
    validate_resize_params(mode, scale_percent, width, height, max_edge)
    if mode == "scale":
        assert scale_percent is not None
        factor = scale_percent / 100.0
        target_w = max(1, round(src_w * factor))
        target_h = max(1, round(src_h * factor))
    elif mode == "width":
        assert width is not None
        target_w = int(width)
        target_h = max(1, round(src_h * (target_w / src_w)))
    elif mode == "height":
        assert height is not None
        target_h = int(height)
        target_w = max(1, round(src_w * (target_h / src_h)))
    elif mode == "max_edge":
        assert max_edge is not None
        edge = int(max_edge)
        if src_w >= src_h:
            target_w = edge
            target_h = max(1, round(src_h * (edge / src_w)))
        else:
            target_h = edge
            target_w = max(1, round(src_w * (edge / src_h)))
    else:
        assert width is not None and height is not None
        target_w = int(width)
        target_h = int(height)

    if target_w > MAX_RESIZE_DIM or target_h > MAX_RESIZE_DIM:
        raise ValueError(f"缩放后尺寸不能超过 {MAX_RESIZE_DIM}×{MAX_RESIZE_DIM}")
    return target_w, target_h


def build_resized_image(
    source: object,
    mode: str,
    scale_percent: float | None = None,
    width: int | None = None,
    height: int | None = None,
    max_edge: int | None = None,
) -> tuple[bytes, int, int, str, str]:
    """Resize one static image using Lanczos resampling and return encoded bytes plus metadata."""
    from PIL import Image, ImageOps

    with Image.open(source) as opened:
        if getattr(opened, "is_animated", False):
            raise ValueError("暂不支持动图缩放")
        source_format = (opened.format or "PNG").upper()
        image = ImageOps.exif_transpose(opened)
        target_w, target_h = compute_resized_size(
            image.width, image.height, mode, scale_percent, width, height, max_edge
        )
        resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        resized = image if (target_w, target_h) == (image.width, image.height) else image.resize((target_w, target_h), resampling)
        return _encode_static_image(resized, source_format)


def resize_image_resource(
    db: Session,
    resource: Resource,
    mode: str,
    scale_percent: float | None = None,
    width: int | None = None,
    height: int | None = None,
    max_edge: int | None = None,
) -> Resource:
    """Create a resized resource beside its source without modifying the original."""
    if resource.media_type != "image":
        raise ValueError("仅支持图片缩放")
    storage = get_storage()
    if not storage.exists(resource.storage_key):
        raise ValueError("原始图片文件不存在")

    data, out_w, out_h, extension, mime = build_resized_image(
        storage.abs_path(resource.storage_key),
        mode,
        scale_percent=scale_percent,
        width=width,
        height=height,
        max_edge=max_edge,
    )
    return _save_derived_image_resource(
        db,
        resource,
        data,
        out_w,
        out_h,
        extension,
        mime,
        f"scale_{out_w}x{out_h}",
        {"source_image": resource.id, "resize_mode": mode, "target_size": [out_w, out_h]},
    )


def build_video_thumbnail(video_path: str) -> bytes:
    """Extract and scale the first decodable video frame as JPEG bytes."""
    result = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-ss", "0", "-i", video_path,
            "-frames:v", "1", "-vf",
            f"scale={THUMBNAIL_SIZE[0]}:{THUMBNAIL_SIZE[1]}:force_original_aspect_ratio=decrease",
            "-q:v", "2", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0 or not result.stdout:
        raise RuntimeError(result.stderr.decode("utf-8", errors="ignore") or "无法提取视频首帧")
    return result.stdout


def probe_media_metadata(media_path: str) -> tuple[int | None, int | None, int | None]:
    """Return width, height and rounded duration using ffprobe when available."""
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", media_path],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode != 0:
        return None, None, None
    payload = json.loads(result.stdout or "{}")
    video = next((stream for stream in payload.get("streams", []) if stream.get("codec_type") == "video"), {})
    duration_value = payload.get("format", {}).get("duration") or next(
        (stream.get("duration") for stream in payload.get("streams", []) if stream.get("duration")), None
    )
    duration = max(0, round(float(duration_value))) if duration_value is not None else None
    return video.get("width"), video.get("height"), duration


def ensure_media_metadata(db: Session, resource: Resource) -> None:
    if resource.media_type not in ("video", "audio") or resource.deleted_at is not None:
        return
    if resource.duration is not None and (resource.media_type == "audio" or (resource.width and resource.height)):
        return
    storage = get_storage()
    if not storage.exists(resource.storage_key):
        return
    try:
        width, height, duration = probe_media_metadata(storage.abs_path(resource.storage_key))
        resource.width = resource.width or width
        resource.height = resource.height or height
        resource.duration = resource.duration if resource.duration is not None else duration
        db.commit()
        db.refresh(resource)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("媒体元数据补全失败 resource=%s: %s", resource.id, exc)


def ensure_thumbnail(db: Session, resource: Resource) -> bool:
    """Create a missing thumbnail for an existing image or video resource on demand."""
    if resource.media_type not in ("image", "video") or resource.deleted_at is not None:
        return False

    storage = get_storage()
    current_thumb_key = thumbnail_storage_key(resource.storage_key)
    if resource.thumb_key == current_thumb_key and storage.exists(current_thumb_key):
        return True
    if not storage.exists(resource.storage_key):
        return False

    if storage.exists(current_thumb_key):
        resource.thumb_key = current_thumb_key
        db.commit()
        db.refresh(resource)
        return True

    with _thumb_lock(resource.id):
        if storage.exists(current_thumb_key):
            if resource.thumb_key != current_thumb_key:
                resource.thumb_key = current_thumb_key
                db.commit()
                db.refresh(resource)
            return True
        try:
            if resource.media_type == "video":
                thumb_data = build_video_thumbnail(storage.abs_path(resource.storage_key))
                width = height = None
            else:
                data = storage.read(resource.storage_key)
                thumb_data, width, height = build_image_thumbnail(data)
            storage.save_bytes(thumb_data, current_thumb_key)
            resource.thumb_key = current_thumb_key
            resource.width = resource.width or width
            resource.height = resource.height or height
            db.commit()
            db.refresh(resource)
            return True
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("历史媒体缩略图补全失败 resource=%s: %s", resource.id, exc)
            return False


async def upload_resource(
    db: Session,
    file: UploadFile,
    owner_id: Optional[int],
    direction: str = "input",
    media_type: str = "image",
) -> Resource:
    size = 0
    hasher = hashlib.sha256()
    while chunk := await file.read(UPLOAD_CHUNK_SIZE):
        size += len(chunk)
        if size > MAX_SIZE:
            raise ValueError("文件不能超过 2GB")
        hasher.update(chunk)
    sha = hasher.hexdigest()
    await file.seek(0)

    def _find_existing() -> Resource | None:
        return db.query(Resource).filter(
            Resource.sha256 == sha, Resource.owner_id == owner_id, Resource.deleted_at.is_(None)
        ).first()

    existing = await run_in_threadpool(_find_existing)
    if existing:
        return existing

    ext = os.path.splitext(file.filename or "")[1] or ""
    safe_name = (file.filename or f"{sha[:16]}{ext}").replace("/", "_")
    key = f"resources/{datetime.now(timezone.utc):%Y-%m}/{sha[:16]}/{safe_name}"
    storage = get_storage()
    await run_in_threadpool(storage.save_file, file.file, key)

    mime = file.content_type or "application/octet-stream"

    def _finalize_upload() -> Resource:
        width = height = None
        thumb_key: Optional[str] = None
        if media_type == "image" and mime.startswith("image/"):
            try:
                thumb_data, width, height = build_image_thumbnail_from_source(storage.abs_path(key))
                thumb_key = thumbnail_storage_key(key)
                storage.save_bytes(thumb_data, thumb_key)
            except Exception as e:  # noqa: BLE001
                logger.warning("缩略图生成失败: %s", e)

        from app.services.resource_folder_service import ensure_upload_folder
        r = Resource(
            owner_id=owner_id,
            folder_id=ensure_upload_folder(db, owner_id).id if owner_id else None,
            media_type=media_type,
            direction=direction,
            filename=safe_name,
            mime=mime,
            size=size,
            sha256=sha,
            storage_key=key,
            thumb_key=thumb_key,
            width=width,
            height=height,
            visibility="private",
        )
        db.add(r)
        db.commit()
        db.refresh(r)
        return r

    return await run_in_threadpool(_finalize_upload)


def get(db: Session, rid: int) -> Optional[Resource]:
    return db.get(Resource, rid)


def list_resources(
    db: Session,
    owner_id: int,
    media_type: Optional[str] = None,
    direction: Optional[str] = None,
    keyword: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    folder_id: Optional[int] = None,
) -> tuple[list[Resource], int]:
    q = db.query(Resource).filter(Resource.deleted_at.is_(None), Resource.owner_id == owner_id)
    if folder_id is not None:
        q = q.filter(Resource.folder_id == folder_id)
    if media_type:
        q = q.filter(Resource.media_type == media_type)
    if direction:
        q = q.filter(Resource.direction == direction)
    if keyword:
        q = q.filter(Resource.filename.contains(keyword))
    total = q.count()
    items = q.order_by(Resource.id.desc()).offset(offset).limit(limit).all()
    return items, total


def storage_summary(db: Session, owner_id: int) -> dict[str, int]:
    """Return per-owner logical storage usage, counting each stored file key once."""
    owner_resources = db.query(Resource).filter(Resource.owner_id == owner_id)
    active_count = owner_resources.filter(Resource.deleted_at.is_(None)).count()
    recycle_bin_count = owner_resources.filter(Resource.deleted_at.is_not(None)).count()

    all_files = db.query(
        Resource.storage_key.label("storage_key"),
        func.max(Resource.size).label("size"),
    ).filter(
        Resource.owner_id == owner_id,
    ).group_by(Resource.storage_key).subquery()
    active_files = db.query(
        Resource.storage_key.label("storage_key"),
        func.max(Resource.size).label("size"),
    ).filter(
        Resource.owner_id == owner_id,
        Resource.deleted_at.is_(None),
    ).group_by(Resource.storage_key).subquery()

    total_bytes = int(db.query(func.coalesce(func.sum(all_files.c.size), 0)).scalar() or 0)
    active_bytes = int(db.query(func.coalesce(func.sum(active_files.c.size), 0)).scalar() or 0)
    return {
        "total_bytes": total_bytes,
        "active_bytes": active_bytes,
        "recycle_bin_bytes": max(0, total_bytes - active_bytes),
        "total_count": active_count + recycle_bin_count,
        "active_count": active_count,
        "recycle_bin_count": recycle_bin_count,
    }


def soft_delete(db: Session, r: Resource) -> None:
    r.deleted_at = datetime.now(timezone.utc)
    db.commit()


def _resource_storage_keys(resource: Resource) -> set[str]:
    """All storage keys (primary + thumbnails) owned by a resource."""
    stem, _ = os.path.splitext(resource.storage_key or "")
    return {
        key
        for key in (
            resource.storage_key,
            resource.thumb_key,
            f"{stem}.thumb.jpg" if stem else None,
            thumbnail_storage_key(resource.storage_key) if resource.storage_key else None,
        )
        if key
    }


def permanently_delete_resource(
    db: Session, resource: Resource, force: bool = False
) -> tuple[str, str | None]:
    """Purge a recycled resource, or restore it when active business records still use it.

    force=True: user explicitly confirmed purging referenced materials — clear every
    referencing row (takes pinned by them included) instead of restoring.
    """
    from app.models import ProjectResourceLink, Share, SourceDocument, Take, TaskResource

    resource_id = resource.id
    if force:
        from sqlalchemy import text

        freed = (
            db.query(TaskResource)
            .filter(TaskResource.resource_id == resource_id)
            .delete(synchronize_session=False)
        )
        freed += (
            db.query(ProjectResourceLink)
            .filter(ProjectResourceLink.resource_id == resource_id)
            .delete(synchronize_session=False)
        )
        source_docs = (
            db.query(SourceDocument.id).filter(SourceDocument.resource_id == resource_id).all()
        )
        for (sd_id,) in source_docs:
            # Pin chain: source_chapters / adaptation_candidates pin document_id
            # (NOT NULL); v3_script_ledger_versions pins both document_id and
            # analysis_id → novel_analysis_versions. Force mode deletes these
            # descendant rows outright: ledger rows first, then chapters /
            # candidates / analyses, then the document row itself.
            analysis_ids = [
                row[0]
                for row in db.execute(
                    text("SELECT id FROM novel_analysis_versions WHERE document_id = :d"),
                    {"d": sd_id},
                ).fetchall()
            ]
            ledger_cond = (
                f"analysis_id IN ({','.join(str(a) for a in analysis_ids)}) "
                if analysis_ids
                else ""
            ) + " OR document_id = :d"
            ledger_ids = [
                row[0]
                for row in db.execute(
                    text(f"SELECT id FROM v3_script_ledger_versions WHERE {ledger_cond}"),
                    {"d": sd_id},
                ).fetchall()
            ]
            if ledger_ids:
                # Ledger versions are pinned by their own beat/decision/scene
                # children (NO ACTION) — clear those descendants first.
                lid_list = ",".join(str(l) for l in ledger_ids)
                freed += db.execute(
                    text(f"DELETE FROM v3_story_beats WHERE ledger_id IN ({lid_list})")
                ).rowcount
                freed += db.execute(
                    text(f"DELETE FROM v3_ledger_decisions WHERE ledger_version_id IN ({lid_list})")
                ).rowcount
                freed += db.execute(
                    text(f"DELETE FROM v3_ledger_scenes WHERE ledger_version_id IN ({lid_list})")
                ).rowcount
                freed += db.execute(
                    text(f"DELETE FROM v3_script_ledger_versions WHERE id IN ({lid_list})")
                ).rowcount
            freed += db.execute(
                text("DELETE FROM source_chapters WHERE document_id = :d"),
                {"d": sd_id},
            ).rowcount
            freed += db.execute(
                text("DELETE FROM adaptation_candidates WHERE document_id = :d"),
                {"d": sd_id},
            ).rowcount
            for a_id in analysis_ids:
                freed += db.execute(
                    text("DELETE FROM novel_analysis_versions WHERE id = :a"),
                    {"a": a_id},
                ).rowcount
            db.query(SourceDocument).filter(SourceDocument.id == sd_id).delete(synchronize_session=False)
            freed += 1
        take_hit = (
            db.query(Take.id).filter(Take.resource_id == resource_id).first()
        )
        if take_hit:
            from app.models import ShotTaskLink, V3ManifestItemTaskLink

            take_ids = db.query(Take.id).filter(Take.resource_id == resource_id)
            freed += (
                db.query(ShotTaskLink)
                .filter(ShotTaskLink.take_id.in_(take_ids))
                .delete(synchronize_session=False)
            )
            freed += (
                db.query(V3ManifestItemTaskLink)
                .filter(V3ManifestItemTaskLink.take_id.in_(take_ids))
                .delete(synchronize_session=False)
            )
            freed += (
                db.query(Take).filter(Take.resource_id == resource_id).delete(synchronize_session=False)
            )
        freed += (
            db.query(Share).filter(Share.resource_id == resource_id).delete(synchronize_session=False)
        )
        try:
            db.delete(resource)
            db.flush()
            db.commit()
        except Exception:  # noqa: BLE001 — residual FK pins the row; report failure cleanly
            db.rollback()
            raise
        storage = get_storage()
        for key in _resource_storage_keys(resource):
            try:
                storage.delete(key)
            except Exception:  # noqa: BLE001
                logger.warning("强制删除素材文件失败 resource=%s key=%s", resource_id, key)
        return "deleted", str(freed)
    protected_by: list[str] = []
    if db.query(Take.id).filter(Take.resource_id == resource_id).first():
        protected_by.append("镜头版本")
    if db.query(SourceDocument.id).filter(SourceDocument.resource_id == resource_id).first():
        protected_by.append("短剧源文档")
    if db.query(ProjectResourceLink.id).filter(ProjectResourceLink.resource_id == resource_id).first():
        protected_by.append("项目素材")
    if db.query(Share.id).filter(Share.resource_id == resource_id).first():
        protected_by.append("分享链接")
    if protected_by:
        resource.deleted_at = None
        db.commit()
        db.refresh(resource)
        return "restored", f"仍被{'、'.join(protected_by)}使用，已自动恢复"

    storage_keys = _resource_storage_keys(resource)
    try:
        db.query(TaskResource).filter(TaskResource.resource_id == resource_id).delete(synchronize_session=False)
        db.delete(resource)
        db.flush()
        db.commit()
    except Exception:
        db.rollback()
        raise

    storage = get_storage()
    for key in storage_keys:
        try:
            storage.delete(key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("永久删除素材文件失败 resource=%s key=%s: %s", resource_id, key, exc)
    return "deleted", None


def _resource_file_exists(resource: Resource) -> bool:
    """True when the primary storage file for a resource still exists on disk."""
    key = resource.storage_key
    if not key:
        return False
    try:
        return get_storage().exists(key)
    except Exception:  # noqa: BLE001
        logger.warning("失效检测读取存储失败 resource=%s key=%s", resource.id, key)
        return False


def scan_missing_resources(db: Session, limit: int = 200, offset: int = 0) -> dict:
    """List active resources whose primary file is missing from storage (dry-run view)."""
    from app.models import TaskResource

    rows = (
        db.query(Resource)
        .filter(Resource.deleted_at.is_(None))
        .order_by(Resource.id)
        .all()
    )
    missing = [r for r in rows if not _resource_file_exists(r)]
    total = len(missing)
    page = missing[offset: offset + limit]
    now = datetime.now(timezone.utc)
    items = []
    for r in page:
        take_hit = db.execute(
            text("SELECT 1 FROM drama_takes WHERE resource_id = :rid LIMIT 1"),
            {"rid": r.id},
        ).first()
        items.append(
            {
                "id": r.id,
                "media_type": r.media_type,
                "direction": r.direction,
                "title": os.path.basename(r.storage_key or "") or None,
                "storage_key": r.storage_key,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "referenced_by_task": bool(
                    db.query(TaskResource.id)
                    .filter(TaskResource.resource_id == r.id)
                    .first()
                ),
                "in_take": bool(take_hit),
            }
        )
    return {"total": total, "items": items}


def purge_missing_resources(db: Session, actor_is_admin: bool = True, lock_version_note: str | None = None) -> dict:
    """Remove DB records whose primary file is gone; detach task links; archive FK-locked ones.

    Rules:
    - Scanned set: active (deleted_at IS NULL) resources with missing primary file.
    - Referenced by Take (RESTRICT FK drama_takes.resource_id): move to recycle bin
      (deleted_at=now) instead of hard delete, so history panels keep rows while the
      library stops showing broken tiles.
    - Otherwise: detach TaskResource rows (they only record task provenance), then
      permanently delete the record. thumb/grid sidecar files, when partially
      present, are also dropped.
    """
    from app.models import TaskResource

    removed = 0
    archived = 0
    freed_rows = 0
    protected: list[int] = []
    detail = {"removed_ids": [], "archived_ids": []}

    rows = (
        db.query(Resource)
        .filter(Resource.deleted_at.is_(None))
        .order_by(Resource.id)
        .all()
    )
    storage = get_storage()
    for r in rows:
        if _resource_file_exists(r):
            continue
        rid = r.id
        stem, _ = os.path.splitext(r.storage_key or "")
        sidecar_keys = [
            k
            for k in (
                r.thumb_key,
                grid_thumb_storage_key(r.storage_key) if r.storage_key else None,
                f"{stem}.thumb.jpg" if stem else None,
            )
            if k
        ]
        # RESTRICT FK guard via raw text: drama_takes → archive to recycle bin;
        # source_documents / project_resource_links → detach their rows
        # (they are provenance links to a now-dead file); any other FK-protected
        # row fails safe and archives the resource.
        has_take = db.execute(
            text("SELECT 1 FROM drama_takes WHERE resource_id = :rid LIMIT 1"),
            {"rid": rid},
        ).first()
        if has_take:
            r.deleted_at = datetime.now(timezone.utc)
            archived += 1
            detail["archived_ids"].append(rid)
            continue
        for link_table in ("source_documents", "project_resource_links"):
            link_hit = db.execute(
                text(f"SELECT 1 FROM {link_table} WHERE resource_id = :rid LIMIT 1"),
                {"rid": rid},
            ).first()
            if not link_hit:
                continue
            if link_table == "source_documents":
                # v3_script_ledger_versions.document_id is NO ACTION — a ledger
                # version pins its document; archive the resource instead of
                # tearing provenance history away underneath it.
                ledger_hit = db.execute(
                    text(
                        "SELECT 1 FROM v3_script_ledger_versions v "
                        "JOIN source_documents sd ON sd.id = v.document_id "
                        "WHERE sd.resource_id = :rid LIMIT 1"
                    ),
                    {"rid": rid},
                ).first()
                if ledger_hit:
                    r.deleted_at = datetime.now(timezone.utc)
                    archived += 1
                    detail["archived_ids"].append(rid)
                    continue
            db.execute(
                text(f"DELETE FROM {link_table} WHERE resource_id = :rid"),
                {"rid": rid},
            )
            freed_rows += 1
        # detach task provenance rows that point at the dead resource
        freed_rows += (
            db.query(TaskResource)
            .filter(TaskResource.resource_id == rid)
            .delete(synchronize_session=False)
        )
        db.delete(r)
        try:
            db.flush()
        except Exception:  # noqa: BLE001 — last-resort FK guard: archive instead of failing the whole purge
            db.rollback()
            fresh = db.get(Resource, rid)
            if fresh is None:
                continue
            if not _resource_file_exists(fresh):
                fresh.deleted_at = datetime.now(timezone.utc)
                archived += 1
                detail["archived_ids"].append(rid)
                db.commit()
            continue
        removed += 1
        detail["removed_ids"].append(rid)
        for key in sidecar_keys:
            try:
                storage.delete(key)
            except Exception:  # noqa: BLE001
                pass
        if removed % 200 == 0:
            db.commit()
    db.commit()
    logger.info(
        "失效资源清理: removed=%s archived=%s detached_task_links=%s",
        removed,
        archived,
        freed_rows,
    )
    return {
        "removed": removed,
        "archived": archived,
        "detached_task_links": freed_rows,
        **detail,
    }
