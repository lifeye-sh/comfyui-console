"""自由画布内置视频剪辑：时间轴版本 CRUD + Phase 2 专业视听/字幕/转场 + 后台异步 FFmpeg 渲染。

设计要点（canvas_video_editor_plan §3-§5）：
- 时间轴挂在画布下，一张画布默认一条「主时间轴」，可复制出多个版本；
- timeline_json 为非破坏性描述，仅引用 resource_id（与画布节点弱耦合）；
- 主画面轨支持：裁剪/分割、变速(0.25x-4x)、倒放、尾帧定格、静图 Ken Burns 运镜、
  调色与滤镜预设、片间转场（crossfade/fade_black/slide_left/slide_right）；
- 音频轨支持：多轨 BGM/配音/音效、独立音量与静音、淡入淡出；
- 字幕轨支持：自定义样式、导入/台词自动切分、后端 libass 烧录（Noto Sans CJK）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.models import FreeCanvasBoard, FreeCanvasTimeline, FreeCanvasTimelineRender, Resource
from app.short_drama.free_canvas_service import (
    BoardConflictError,
    BoardNotFoundError,
    ValidationError,
    _owned_project,
    lock_board_for_write,
)

logger = logging.getLogger(__name__)

ASPECT_RATIOS: dict[str, tuple[int, int] | None] = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1), "source": None}
RESOLUTION_SHORT_SIDE: dict[str, int | None] = {"720p": 720, "1080p": 1080, "source": None}
FPS_CHOICES = (24, 30)
FIT_MODES = ("cover", "contain")
CLIP_FIT_MODES = ("inherit", "cover", "contain")
TRANSITION_TYPES = ("none", "crossfade", "fade_black", "slide_left", "slide_right")
XFADE_MAP = {
    "crossfade": "fade",
    "fade_black": "fadeblack",
    "slide_left": "slideleft",
    "slide_right": "slideright",
}
KEN_BURNS_PRESETS = ("zoom_in", "zoom_out", "pan_left", "pan_right")
COLOR_PRESETS: dict[str, dict[str, Any]] = {
    "none": {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0, "tint": None},
    "warm": {"brightness": 0.02, "contrast": 1.06, "saturation": 1.22, "tint": "rs=0.06:gs=0.02:bs=-0.06"},
    "cool": {"brightness": 0.0, "contrast": 1.08, "saturation": 1.08, "tint": "rs=-0.05:gs=0.0:bs=0.08"},
    "vintage": {"brightness": 0.02, "contrast": 0.92, "saturation": 0.72, "tint": "rs=0.05:gs=0.02:bs=-0.05"},
    "bw": {"brightness": 0.0, "contrast": 1.15, "saturation": 0.0, "tint": None},
}

MAX_VIDEO_CLIPS = 200
MAX_AUDIO_TRACKS = 6
MAX_AUDIO_CLIPS = 100
MAX_SUBTITLE_CLIPS = 500
MAX_OVERLAY_CLIPS = 100
OVERLAY_KINDS = ("sticker", "text", "mosaic")
MOSAIC_MODES = ("pixelate", "blur")
IMAGE_MIN_MS, IMAGE_MAX_MS, IMAGE_DEFAULT_MS = 500, 60_000, 3_000
FREEZE_MIN_MS, FREEZE_MAX_MS = 500, 10_000
TRANSITION_MIN_MS, TRANSITION_MAX_MS = 200, 2_000
FADE_MAX_MS = 10_000
MIN_CLIP_MS = 100
ACTIVE_STATUSES = ("queued", "running")
DEFAULT_TITLE = "主时间轴"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- 归一化与时序推导 ----

def _int(value: Any, default: int | None = None) -> int | None:
    try:
        if value is None or value == "":
            return default
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def _float(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:  # NaN
        return default
    return max(lo, min(hi, v))


def _color(value: Any, default: str = "#000000") -> str:
    s = str(value or "").strip()
    return s if re.fullmatch(r"#[0-9a-fA-F]{6}", s) else default


def _clip_id(value: Any, prefix: str) -> str:
    s = str(value or "").strip()
    return s[:64] if re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", s) else f"{prefix}_{uuid.uuid4().hex[:10]}"


def _normalize_transition(raw: Any) -> dict[str, Any]:
    d = raw if isinstance(raw, dict) else {}
    t = d.get("type") if d.get("type") in TRANSITION_TYPES else "none"
    dur = _int(d.get("duration_ms"), 500) or 500
    dur = max(TRANSITION_MIN_MS, min(TRANSITION_MAX_MS, dur))
    return {"type": t, "duration_ms": dur}


def _normalize_ken_burns(raw: Any) -> dict[str, Any]:
    d = raw if isinstance(raw, dict) else {}
    preset = d.get("preset") if d.get("preset") in KEN_BURNS_PRESETS else "zoom_in"
    return {
        "enabled": bool(d.get("enabled")),
        "preset": preset,
        "intensity": round(_float(d.get("intensity"), 0.15, 0.05, 0.4), 3),
    }


def _normalize_color(raw: Any) -> dict[str, Any]:
    d = raw if isinstance(raw, dict) else {}
    preset = d.get("preset") if d.get("preset") in COLOR_PRESETS else "none"
    return {
        "preset": preset,
        "brightness": round(_float(d.get("brightness"), 0.0, -0.5, 0.5), 3),
        "contrast": round(_float(d.get("contrast"), 1.0, 0.5, 2.0), 3),
        "saturation": round(_float(d.get("saturation"), 1.0, 0.0, 2.5), 3),
    }


def _normalize_subtitle_style(raw: Any) -> dict[str, Any]:
    d = raw if isinstance(raw, dict) else {}
    return {
        "font_size": max(16, min(96, _int(d.get("font_size"), 32) or 32)),
        "color": _color(d.get("color"), "#FFFFFF"),
        "stroke_color": _color(d.get("stroke_color"), "#000000"),
        "stroke_width": round(_float(d.get("stroke_width"), 2.0, 0.0, 8.0), 2),
        "bg_opacity": round(_float(d.get("bg_opacity"), 0.45, 0.0, 1.0), 2),
        "y_percent": round(_float(d.get("y_percent"), 86.0, 5.0, 95.0), 1),
    }


def video_clip_duration_ms(clip: dict[str, Any]) -> int:
    """主画面轨单片段自身渲染时长（毫秒，已计入变速与尾帧定格，未减转场重叠）。"""
    if clip.get("media_type") == "image":
        return max(IMAGE_MIN_MS, min(IMAGE_MAX_MS, int(clip.get("duration_ms") or IMAGE_DEFAULT_MS)))
    end = clip.get("trim_end_ms")
    if end is None:
        return 0
    span = max(0, int(end) - int(clip.get("trim_start_ms") or 0))
    speed = _float(clip.get("speed"), 1.0, 0.25, 4.0)
    play_ms = max(MIN_CLIP_MS, int(round(span / speed))) if span > 0 else 0
    freeze_ms = int(clip.get("freeze_frame_ms") or 0)
    return play_ms + (max(FREEZE_MIN_MS, min(FREEZE_MAX_MS, freeze_ms)) if freeze_ms > 0 else 0)


def compute_video_layout(clips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """计算主画面轨所有片段的成片起止时间（毫秒）与有效转场重叠，前后端算法保持一致。"""
    if not clips:
        return []
    durations = [video_clip_duration_ms(c) for c in clips]
    overlaps: list[int] = []
    prev_ov = 0
    for i, clip in enumerate(clips):
        if i >= len(clips) - 1:
            overlaps.append(0)
            continue
        tr = clip.get("transition_out") or {}
        ttype = tr.get("type") or "none"
        if ttype == "none" or ttype not in XFADE_MAP:
            ov = 0
        else:
            req = int(tr.get("duration_ms") or 500)
            max_pair = int(min(durations[i], durations[i + 1]) * 0.42)
            avail_cur = max(0, durations[i] - prev_ov - MIN_CLIP_MS)
            avail_nxt = max(0, durations[i + 1] - MIN_CLIP_MS)
            ov = min(req, max_pair, avail_cur, avail_nxt)
            if ov < 150:
                ov = 0
        overlaps.append(ov)
        prev_ov = ov

    placed: list[dict[str, Any]] = []
    cursor = 0
    for i, clip in enumerate(clips):
        dur = durations[i]
        start = cursor
        end = start + dur
        placed.append({
            "clip": clip,
            "index": i,
            "duration_ms": dur,
            "start_ms": start,
            "end_ms": end,
            "transition_overlap_ms": overlaps[i],
        })
        cursor = end - overlaps[i]
    return placed


def normalize_timeline(raw: Any) -> dict[str, Any]:
    """校验并补全 timeline_json。"""
    data = raw if isinstance(raw, dict) else {}
    canvas_in = data.get("canvas") if isinstance(data.get("canvas"), dict) else {}
    canvas = {
        **canvas_in,
        "fit_mode": canvas_in.get("fit_mode") if canvas_in.get("fit_mode") in FIT_MODES else "cover",
        "background_color": _color(canvas_in.get("background_color")),
    }

    video_clips: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in (data.get("video_clips") or [])[:MAX_VIDEO_CLIPS]:
        if not isinstance(item, dict):
            continue
        rid = _int(item.get("resource_id"))
        if not rid or rid <= 0:
            continue
        clip = dict(item)
        clip["id"] = _clip_id(item.get("id"), "vc")
        if clip["id"] in seen:
            clip["id"] = _clip_id(None, "vc")
        seen.add(clip["id"])
        clip["resource_id"] = rid
        clip["media_type"] = "image" if item.get("media_type") == "image" else "video"
        node_id = _int(item.get("source_node_id"))
        clip["source_node_id"] = node_id if node_id and node_id > 0 else None
        clip["title"] = str(item.get("title") or "")[:200]
        clip["volume"] = _float(item.get("volume"), 1.0, 0.0, 2.0)
        clip["muted"] = bool(item.get("muted"))
        clip["fit_mode"] = item.get("fit_mode") if item.get("fit_mode") in CLIP_FIT_MODES else "inherit"
        clip["transition_out"] = _normalize_transition(item.get("transition_out"))
        clip["color"] = _normalize_color(item.get("color"))

        if clip["media_type"] == "image":
            clip["duration_ms"] = max(IMAGE_MIN_MS, min(IMAGE_MAX_MS, _int(item.get("duration_ms"), IMAGE_DEFAULT_MS) or IMAGE_DEFAULT_MS))
            clip["ken_burns"] = _normalize_ken_burns(item.get("ken_burns"))
            clip["speed"] = 1.0
            clip["reverse"] = False
            clip["freeze_frame_ms"] = None
            for key in ("trim_start_ms", "trim_end_ms", "source_duration_ms"):
                clip.pop(key, None)
        else:
            src = _int(item.get("source_duration_ms"))
            src = src if src and src > 0 else None
            start = max(0, _int(item.get("trim_start_ms"), 0) or 0)
            end = _int(item.get("trim_end_ms"))
            if end is None or end <= 0:
                end = src
            if src is not None:
                start = min(start, max(0, src - MIN_CLIP_MS))
                end = min(end if end is not None else src, src)
            if end is not None and end - start < MIN_CLIP_MS:
                end = start + MIN_CLIP_MS
            clip["source_duration_ms"] = src
            clip["trim_start_ms"] = start
            clip["trim_end_ms"] = end
            clip["speed"] = round(_float(item.get("speed"), 1.0, 0.25, 4.0), 2)
            clip["reverse"] = bool(item.get("reverse"))
            ff = _int(item.get("freeze_frame_ms"))
            clip["freeze_frame_ms"] = max(FREEZE_MIN_MS, min(FREEZE_MAX_MS, ff)) if ff and ff > 0 else None
            clip.pop("duration_ms", None)
            clip.pop("ken_burns", None)
        video_clips.append(clip)

    audio_tracks: list[dict[str, Any]] = []
    for t_index, track_in in enumerate((data.get("audio_tracks") or [])[:MAX_AUDIO_TRACKS]):
        if not isinstance(track_in, dict):
            continue
        clips: list[dict[str, Any]] = []
        for item in (track_in.get("clips") or [])[:MAX_AUDIO_CLIPS]:
            if not isinstance(item, dict):
                continue
            rid = _int(item.get("resource_id"))
            if not rid or rid <= 0:
                continue
            src = _int(item.get("source_duration_ms"))
            src = src if src and src > 0 else None
            start = max(0, _int(item.get("trim_start_ms"), 0) or 0)
            end = _int(item.get("trim_end_ms"))
            if end is None or end <= 0:
                end = src
            if src is not None and end is not None:
                end = min(end, src)
            if end is not None and end - start < MIN_CLIP_MS:
                end = start + MIN_CLIP_MS
            node_id = _int(item.get("source_node_id"))
            clips.append({
                **item,
                "id": _clip_id(item.get("id"), "ac"),
                "resource_id": rid,
                "source_node_id": node_id if node_id and node_id > 0 else None,
                "title": str(item.get("title") or "")[:200],
                "start_ms": max(0, _int(item.get("start_ms"), 0) or 0),
                "trim_start_ms": start,
                "trim_end_ms": end,
                "source_duration_ms": src,
                "volume": _float(item.get("volume"), 1.0, 0.0, 2.0),
                "fade_in_ms": max(0, min(FADE_MAX_MS, _int(item.get("fade_in_ms"), 0) or 0)),
                "fade_out_ms": max(0, min(FADE_MAX_MS, _int(item.get("fade_out_ms"), 0) or 0)),
            })
        audio_tracks.append({
            **track_in,
            "id": _clip_id(track_in.get("id"), "at"),
            "name": str(track_in.get("name") or f"音轨 {t_index + 1}")[:64],
            "role": track_in.get("role") if track_in.get("role") in ("bgm", "voice", "sfx") else "bgm",
            "muted": bool(track_in.get("muted")),
            "volume": _float(track_in.get("volume"), 1.0, 0.0, 2.0),
            "clips": clips,
        })

    subtitles: list[dict[str, Any]] = []
    sub_seen: set[str] = set()
    for item in (data.get("subtitle_clips") or [])[:MAX_SUBTITLE_CLIPS]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()[:300]
        if not text:
            continue
        sid = _clip_id(item.get("id"), "sc")
        if sid in sub_seen:
            sid = _clip_id(None, "sc")
        sub_seen.add(sid)
        s_ms = max(0, _int(item.get("start_ms"), 0) or 0)
        e_ms = max(s_ms + MIN_CLIP_MS, _int(item.get("end_ms"), s_ms + 2000) or (s_ms + 2000))
        subtitles.append({
            "id": sid,
            "text": text,
            "start_ms": s_ms,
            "end_ms": e_ms,
            "style": _normalize_subtitle_style(item.get("style")),
        })

    overlays: list[dict[str, Any]] = []
    ov_seen: set[str] = set()
    for item in (data.get("overlay_clips") or [])[:MAX_OVERLAY_CLIPS]:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        if kind not in OVERLAY_KINDS:
            continue
        rid = _int(item.get("resource_id"))
        text_val = str(item.get("text") or "").strip()[:300]
        if kind == "sticker" and (not rid or rid <= 0):
            continue
        if kind == "text" and not text_val:
            continue
        oid = _clip_id(item.get("id"), "ov")
        if oid in ov_seen:
            oid = _clip_id(None, "ov")
        ov_seen.add(oid)
        s_ms = max(0, _int(item.get("start_ms"), 0) or 0)
        e_ms = max(s_ms + MIN_CLIP_MS, _int(item.get("end_ms"), s_ms + 3000) or (s_ms + 3000))
        ow = round(_float(item.get("w"), 0.25, 0.03, 1.0), 4)
        oh = round(_float(item.get("h"), 0.18, 0.03, 1.0), 4)
        ox = round(_float(item.get("x"), 0.1, 0.0, max(0.0, 1.0 - ow)), 4)
        oy = round(_float(item.get("y"), 0.1, 0.0, max(0.0, 1.0 - oh)), 4)
        ov: dict[str, Any] = {
            "id": oid,
            "kind": kind,
            "title": str(item.get("title") or "")[:120],
            "start_ms": s_ms,
            "end_ms": e_ms,
            "x": ox,
            "y": oy,
            "w": ow,
            "h": oh,
            "opacity": round(_float(item.get("opacity"), 1.0, 0.05, 1.0), 2),
        }
        if kind == "sticker":
            ov["resource_id"] = rid
        elif kind == "text":
            ov["text"] = text_val
            ov["font_size"] = max(14, min(120, _int(item.get("font_size"), 40) or 40))
            ov["color"] = _color(item.get("color"), "#FFFFFF")
            ov["stroke_color"] = _color(item.get("stroke_color"), "#000000")
            ov["stroke_width"] = round(_float(item.get("stroke_width"), 2.0, 0.0, 8.0), 2)
            ov["bg_color"] = _color(item.get("bg_color"), "#000000")
            ov["bg_opacity"] = round(_float(item.get("bg_opacity"), 0.0, 0.0, 1.0), 2)
        elif kind == "mosaic":
            ov["mosaic_mode"] = item.get("mosaic_mode") if item.get("mosaic_mode") in MOSAIC_MODES else "pixelate"
            ov["intensity"] = max(4, min(48, _int(item.get("intensity"), 18) or 18))
        overlays.append(ov)

    return {
        **{
            k: v
            for k, v in data.items()
            if k not in ("canvas", "video_clips", "audio_tracks", "subtitle_clips", "overlay_clips")
        },
        "schema_version": 1,
        "canvas": canvas,
        "video_clips": video_clips,
        "audio_tracks": audio_tracks,
        "subtitle_clips": subtitles,
        "overlay_clips": overlays,
    }


def timeline_duration_ms(timeline: dict[str, Any]) -> int:
    placed = compute_video_layout(timeline.get("video_clips") or [])
    return int(placed[-1]["end_ms"]) if placed else 0


# ---------------------------------------------------------------- 序列化 ----

def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def timeline_out(t: FreeCanvasTimeline) -> dict[str, Any]:
    return {
        "id": t.id,
        "board_id": t.board_id,
        "title": t.title,
        "is_default": bool(t.is_default),
        "aspect_ratio": t.aspect_ratio,
        "fps": t.fps,
        "resolution_preset": t.resolution_preset,
        "timeline": t.timeline_json or normalize_timeline({}),
        "duration_ms": t.duration_ms or 0,
        "lock_version": t.lock_version or 0,
        "created_at": _iso(t.created_at),
        "updated_at": _iso(t.updated_at),
    }


def render_out(r: FreeCanvasTimelineRender) -> dict[str, Any]:
    return {
        "id": r.id,
        "timeline_id": r.timeline_id,
        "board_id": r.board_id,
        "status": r.status,
        "progress": r.progress or 0,
        "export_options": r.export_options or {},
        "output_resource_id": r.output_resource_id,
        "error_message": r.error_message,
        "created_at": _iso(r.created_at),
        "started_at": _iso(r.started_at),
        "finished_at": _iso(r.finished_at),
    }


# ---------------------------------------------------------------- CRUD & 台词导入 ----

def _board(db: Session, owner_id: int, board_id: int) -> FreeCanvasBoard:
    board = db.get(FreeCanvasBoard, int(board_id))
    if not board:
        raise BoardNotFoundError("画布不存在")
    _owned_project(db, owner_id, board.project_id)
    return board


def _active_timelines(db: Session, board_id: int) -> list[FreeCanvasTimeline]:
    return (
        db.query(FreeCanvasTimeline)
        .filter(FreeCanvasTimeline.board_id == board_id, FreeCanvasTimeline.deleted_at.is_(None))
        .order_by(FreeCanvasTimeline.id)
        .all()
    )


def _validate_settings(aspect_ratio: Any = None, fps: Any = None, resolution_preset: Any = None) -> None:
    if aspect_ratio is not None and aspect_ratio not in ASPECT_RATIOS:
        raise ValidationError("不支持的成片比例")
    if fps is not None and int(fps) not in FPS_CHOICES:
        raise ValidationError("帧率仅支持 24 或 30")
    if resolution_preset is not None and resolution_preset not in RESOLUTION_SHORT_SIDE:
        raise ValidationError("不支持的分辨率预设")


def list_timelines(db: Session, owner_id: int, board_id: int) -> list[FreeCanvasTimeline]:
    """列出画布剪辑版本；画布还没有时间轴时自动建默认「主时间轴」。"""
    board = _board(db, owner_id, board_id)
    items = _active_timelines(db, board.id)
    if items:
        return items
    lock_board_for_write(db, board.id)
    items = _active_timelines(db, board.id)
    if not items:
        t = FreeCanvasTimeline(board_id=board.id, title=DEFAULT_TITLE, is_default=True,
                               timeline_json=normalize_timeline({}), duration_ms=0)
        db.add(t)
        db.commit()
        db.refresh(t)
        items = [t]
    return items


def get_timeline(db: Session, owner_id: int, board_id: int, timeline_id: int) -> FreeCanvasTimeline:
    board = _board(db, owner_id, board_id)
    t = db.get(FreeCanvasTimeline, int(timeline_id))
    if not t or t.board_id != board.id or t.deleted_at is not None:
        raise BoardNotFoundError("剪辑版本不存在")
    return t


def create_timeline(
    db: Session, owner_id: int, board_id: int, *, title: str = "", duplicate_from_id: int | None = None,
    aspect_ratio: str | None = None, timeline: dict[str, Any] | None = None,
) -> FreeCanvasTimeline:
    board = _board(db, owner_id, board_id)
    _validate_settings(aspect_ratio=aspect_ratio)
    source = get_timeline(db, owner_id, board.id, duplicate_from_id) if duplicate_from_id else None
    existing = _active_timelines(db, board.id)
    data = normalize_timeline(timeline if timeline is not None else (source.timeline_json if source else {}))
    t = FreeCanvasTimeline(
        board_id=board.id,
        title=(title or "").strip()[:128] or (f"{source.title} 副本" if source else f"剪辑版本 {len(existing) + 1}"),
        is_default=not existing,
        aspect_ratio=aspect_ratio or (source.aspect_ratio if source else "16:9"),
        fps=source.fps if source else 30,
        resolution_preset=source.resolution_preset if source else "1080p",
        timeline_json=data,
        duration_ms=timeline_duration_ms(data),
    )
    db.add(t)
    db.commit()
    db.refresh(t)
    return t


def patch_timeline(
    db: Session, owner_id: int, board_id: int, timeline_id: int, *, lock_version: int | None,
    title: str | None = None, aspect_ratio: str | None = None, fps: int | None = None,
    resolution_preset: str | None = None, timeline: dict[str, Any] | None = None, is_default: bool | None = None,
) -> FreeCanvasTimeline:
    t = get_timeline(db, owner_id, board_id, timeline_id)
    if lock_version is not None and int(lock_version) != int(t.lock_version or 0):
        raise BoardConflictError("剪辑版本已在其他页面修改，请刷新后再保存")
    _validate_settings(aspect_ratio, fps, resolution_preset)
    if title is not None:
        t.title = title.strip()[:128] or t.title
    if aspect_ratio is not None:
        t.aspect_ratio = aspect_ratio
    if fps is not None:
        t.fps = int(fps)
    if resolution_preset is not None:
        t.resolution_preset = resolution_preset
    if timeline is not None:
        data = normalize_timeline(timeline)
        t.timeline_json = data
        t.duration_ms = timeline_duration_ms(data)
    if is_default:
        for other in _active_timelines(db, t.board_id):
            other.is_default = other.id == t.id
    t.lock_version = int(t.lock_version or 0) + 1
    db.commit()
    db.refresh(t)
    return t


def delete_timeline(db: Session, owner_id: int, board_id: int, timeline_id: int) -> None:
    t = get_timeline(db, owner_id, board_id, timeline_id)
    others = [x for x in _active_timelines(db, t.board_id) if x.id != t.id]
    if not others:
        raise ValidationError("至少需要保留一个剪辑版本")
    t.deleted_at = _now()
    if t.is_default:
        t.is_default = False
        others[0].is_default = True
    db.commit()


def _split_dialogue_lines(raw_text: str) -> list[str]:
    """按换行和常见句末标点切分为紧凑的字幕句。"""
    chunks: list[str] = []
    for line in (raw_text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = re.split(r"(?<=[。！？!?；;])\s*", line)
        for p in parts:
            p = p.strip()
            if p:
                chunks.append(p[:120])
    return chunks[:MAX_SUBTITLE_CLIPS]


def _extract_episode_lines(db: Session, episode_id: int) -> list[str]:
    from app.models.short_drama import Episode, Scene, Shot

    ep = db.get(Episode, episode_id)
    if not ep:
        return []
    scenes = db.query(Scene).filter(Scene.episode_id == ep.id).order_by(Scene.sort_order, Scene.id).all()
    lines: list[str] = []
    for sc in scenes:
        shots = db.query(Shot).filter(Shot.scene_id == sc.id).order_by(Shot.sort_order, Shot.id).all()
        for sh in shots:
            if (sh.dialogue or "").strip():
                lines.extend(_split_dialogue_lines(sh.dialogue))
    if not lines and (ep.script_text or "").strip():
        lines = _split_dialogue_lines(ep.script_text)
    return lines


def import_subtitles(
    db: Session, owner_id: int, board_id: int, timeline_id: int, *, text: str | None = None,
    source: str = "text", start_ms: int = 0, end_ms: int | None = None, replace_existing: bool = False,
    style: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """从粘贴台词或画布关联剧集（board.episode_id）按字数比例切分生成字幕条。"""
    board = _board(db, owner_id, board_id)
    t = get_timeline(db, owner_id, board_id, timeline_id)
    if source == "episode":
        if not board.episode_id:
            raise ValidationError("当前画布未关联短剧剧集，请直接粘贴台词文本导入")
        lines = _extract_episode_lines(db, board.episode_id)
        if not lines:
            raise ValidationError("关联剧集暂无可用对白或剧本台词")
    else:
        lines = _split_dialogue_lines(text or "")
        if not lines:
            raise ValidationError("请输入至少一行台词文本")

    data = normalize_timeline(t.timeline_json)
    total_ms = timeline_duration_ms(data)
    span_start = max(0, int(start_ms or 0))
    span_end = int(end_ms) if end_ms and end_ms > span_start else (total_ms if total_ms > span_start else span_start + len(lines) * 2500)
    span = max(len(lines) * 500, span_end - span_start)
    weights = [max(2, len(line)) for line in lines]
    total_w = max(1, sum(weights))
    norm_style = _normalize_subtitle_style(style)

    generated: list[dict[str, Any]] = []
    cursor = float(span_start)
    for i, (line, w) in enumerate(zip(lines, weights)):
        seg = span * (w / total_w)
        s = int(round(cursor))
        e = span_end if i == len(lines) - 1 else int(round(cursor + seg))
        e = max(s + 300, e)
        generated.append({
            "id": _clip_id(None, "sc"),
            "text": line,
            "start_ms": s,
            "end_ms": e,
            "style": norm_style,
        })
        cursor += seg

    if replace_existing:
        data["subtitle_clips"] = generated
    else:
        data["subtitle_clips"] = [*data["subtitle_clips"], *generated][:MAX_SUBTITLE_CLIPS]
    t.timeline_json = normalize_timeline(data)
    t.duration_ms = timeline_duration_ms(t.timeline_json)
    t.lock_version = int(t.lock_version or 0) + 1
    db.commit()
    db.refresh(t)
    return generated


# ---------------------------------------------------------------- 渲染任务 ----

_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="timeline-render")
_cancelled: set[int] = set()
_procs: dict[int, subprocess.Popen] = {}
_lock = threading.Lock()
FFMPEG_STALL_TIMEOUT_SEC = 120.0
STALE_JOB_SECONDS = 900.0


class RenderCancelled(Exception):
    pass


def _accessible_resource(db: Session, rid: int, user: Any) -> Resource:
    r = db.get(Resource, int(rid))
    if not r or r.deleted_at is not None:
        raise ValidationError(f"素材 #{rid} 不存在或已删除")
    if r.owner_id not in (None, user.id) and getattr(user, "role", "") != "admin" and r.visibility == "private":
        raise ValidationError(f"无权使用素材 #{rid}")
    return r


def _submit(render_id: int) -> None:
    """提交后台渲染；测试可 monkeypatch 为同步执行。"""
    _executor.submit(run_render_job, render_id)


def start_render(
    db: Session, user: Any, board_id: int, timeline_id: int, *, resolution_preset: str | None = None,
    fps: int | None = None, write_back_canvas: bool = False, lock_version: int | None = None,
) -> FreeCanvasTimelineRender:
    t = get_timeline(db, user.id, board_id, timeline_id)
    if lock_version is not None and int(lock_version) != int(t.lock_version or 0):
        raise BoardConflictError("剪辑版本有未同步的修改，请保存后再导出")
    _validate_settings(fps=fps, resolution_preset=resolution_preset)
    data = normalize_timeline(t.timeline_json)
    if not data["video_clips"]:
        raise ValidationError("主画面轨还没有片段，先把画布上的视频或图片加入剪辑")
    for clip in data["video_clips"]:
        r = _accessible_resource(db, clip["resource_id"], user)
        expected = "image" if clip["media_type"] == "image" else "video"
        if r.media_type != expected:
            raise ValidationError(f"素材 #{r.id} 类型为 {r.media_type}，与片段类型不符")
    for track in data["audio_tracks"]:
        for clip in track["clips"]:
            r = _accessible_resource(db, clip["resource_id"], user)
            if r.media_type not in ("audio", "video"):
                raise ValidationError(f"素材 #{r.id} 不是音频")
    for ov in data.get("overlay_clips") or []:
        if ov.get("kind") == "sticker" and ov.get("resource_id"):
            r = _accessible_resource(db, int(ov["resource_id"]), user)
            if r.media_type != "image":
                raise ValidationError(f"贴图素材 #{r.id} 不是图片")
    active = (
        db.query(FreeCanvasTimelineRender)
        .filter(FreeCanvasTimelineRender.timeline_id == t.id, FreeCanvasTimelineRender.status.in_(ACTIVE_STATUSES))
        .first()
    )
    if active:
        ref_dt = active.started_at or active.created_at
        with _lock:
            is_live_proc = active.id in _procs
        is_stale = bool(ref_dt and not is_live_proc and (_now() - ref_dt) > timedelta(seconds=STALE_JOB_SECONDS))
        if is_stale:
            active.status = "failed"
            active.error_message = "上次导出任务已超时或中断，已自动清理"
            active.finished_at = _now()
            db.commit()
        else:
            raise BoardConflictError("该剪辑版本已有导出任务在进行中")
    job = FreeCanvasTimelineRender(
        timeline_id=t.id,
        board_id=t.board_id,
        user_id=user.id,
        status="queued",
        progress=0,
        export_options={
            "resolution_preset": resolution_preset or t.resolution_preset,
            "fps": int(fps or t.fps),
            "aspect_ratio": t.aspect_ratio,
            "write_back_canvas": bool(write_back_canvas),
            "title": t.title,
        },
        snapshot_json=data,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    _publish(job)
    _submit(job.id)
    return job


def list_renders(db: Session, owner_id: int, board_id: int, timeline_id: int, limit: int = 20) -> list[FreeCanvasTimelineRender]:
    t = get_timeline(db, owner_id, board_id, timeline_id)
    return (
        db.query(FreeCanvasTimelineRender)
        .filter(FreeCanvasTimelineRender.timeline_id == t.id)
        .order_by(FreeCanvasTimelineRender.id.desc())
        .limit(limit)
        .all()
    )


def get_render(db: Session, owner_id: int, render_id: int) -> FreeCanvasTimelineRender:
    job = db.get(FreeCanvasTimelineRender, int(render_id))
    if not job:
        raise BoardNotFoundError("导出任务不存在")
    _board(db, owner_id, job.board_id)
    return job


def cancel_render(db: Session, owner_id: int, render_id: int) -> FreeCanvasTimelineRender:
    job = get_render(db, owner_id, render_id)
    if job.status not in ACTIVE_STATUSES:
        return job
    with _lock:
        _cancelled.add(job.id)
        proc = _procs.get(job.id)
    if proc and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
    if job.status == "queued":
        job.status = "cancelled"
        job.finished_at = _now()
        db.commit()
        db.refresh(job)
        _publish(job)
    return job


def recover_interrupted_renders(db: Session) -> int:
    rows = db.query(FreeCanvasTimelineRender).filter(FreeCanvasTimelineRender.status.in_(ACTIVE_STATUSES)).all()
    for job in rows:
        job.status = "failed"
        job.error_message = "服务重启导致导出中断，请重新导出"
        job.finished_at = _now()
    if rows:
        db.commit()
    return len(rows)


def _publish(job: FreeCanvasTimelineRender) -> None:
    if not job.user_id:
        return
    from app.core.events import publish_canvas_event_sync

    publish_canvas_event_sync(job.user_id, "timeline_render", render_out(job))


# ---------------------------------------------------------------- FFmpeg Phase 2 滤镜管线 ----

def _probe(path: str) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", path],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False,
        )
        info = json.loads(proc.stdout or "{}") if proc.returncode == 0 else {}
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
        info = {}
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    duration = info.get("format", {}).get("duration") or (video or {}).get("duration")
    try:
        duration_ms = int(float(duration) * 1000) if duration not in (None, "N/A") else None
    except (TypeError, ValueError):
        duration_ms = None
    return {
        "width": int(video["width"]) if video and video.get("width") else None,
        "height": int(video["height"]) if video and video.get("height") else None,
        "has_audio": has_audio,
        "duration_ms": duration_ms,
    }


def _even(v: float) -> int:
    return max(2, int(round(v / 2.0)) * 2)


def output_size(aspect_ratio: str, resolution_preset: str, source_dims: tuple[int, int] | None) -> tuple[int, int]:
    ratio_pair = ASPECT_RATIOS.get(aspect_ratio)
    if ratio_pair:
        ratio = ratio_pair[0] / ratio_pair[1]
    elif source_dims and source_dims[0] and source_dims[1]:
        ratio = source_dims[0] / source_dims[1]
    else:
        ratio = 16 / 9
    short = RESOLUTION_SHORT_SIDE.get(resolution_preset)
    if short is None:
        short = min(source_dims) if source_dims and all(source_dims) else 1080
    short = max(240, min(2160, int(short)))
    if ratio >= 1:
        return _even(short * ratio), _even(short)
    return _even(short), _even(short / ratio)


def _fit_filter(mode: str, w: int, h: int, bg: str) -> str:
    if mode == "contain":
        return (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=0x{bg.lstrip('#')}")
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"


def _color_filters(color: dict[str, Any] | None) -> list[str]:
    c = color or {}
    preset_cfg = COLOR_PRESETS.get(c.get("preset") or "none", COLOR_PRESETS["none"])
    b = max(-0.5, min(0.5, preset_cfg["brightness"] + float(c.get("brightness", 0.0))))
    con = max(0.5, min(2.0, preset_cfg["contrast"] * float(c.get("contrast", 1.0))))
    sat = 0.0 if c.get("preset") == "bw" else max(0.0, min(2.5, preset_cfg["saturation"] * float(c.get("saturation", 1.0))))
    filters: list[str] = []
    if abs(b) > 0.005 or abs(con - 1.0) > 0.005 or abs(sat - 1.0) > 0.005:
        filters.append(f"eq=brightness={b:.3f}:contrast={con:.3f}:saturation={sat:.3f}")
    if preset_cfg.get("tint"):
        filters.append(f"colorbalance={preset_cfg['tint']}")
    return filters


def _atempo_chain(speed: float) -> list[str]:
    """将 0.25..4.0 拆解为 FFmpeg 支持的 [0.5, 2.0] atempo 级联。"""
    s = max(0.25, min(4.0, speed))
    parts: list[str] = []
    while s > 2.0001:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.4999:
        parts.append("atempo=0.5")
        s /= 0.5
    if abs(s - 1.0) > 0.001:
        parts.append(f"atempo={s:.4f}")
    return parts


def _zoompan_filter(kb: dict[str, Any], w: int, h: int, fps: int, duration_ms: int) -> str:
    frames = max(1, int(round(duration_ms * fps / 1000.0)))
    den = max(1, frames - 1)
    intensity = _float(kb.get("intensity"), 0.15, 0.05, 0.4)
    preset = kb.get("preset") or "zoom_in"
    if preset == "zoom_out":
        z_expr = f"{1.0 + intensity:.3f}-{intensity:.3f}*on/{den}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif preset == "pan_left":
        z_expr = f"{1.0 + intensity:.3f}"
        x_expr = f"(iw-iw/zoom)*(1-on/{den})"
        y_expr = "ih/2-(ih/zoom/2)"
    elif preset == "pan_right":
        z_expr = f"{1.0 + intensity:.3f}"
        x_expr = f"(iw-iw/zoom)*(on/{den})"
        y_expr = "ih/2-(ih/zoom/2)"
    else:  # zoom_in
        z_expr = f"1+{intensity:.3f}*on/{den}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    return f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={w}x{h}:fps={fps}"


AUDIO_FORMAT = "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"


def _terminate_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            pass


def _run_ffmpeg(
    render_id: int,
    cmd: list[str],
    duration_ms: int,
    on_progress: Callable[[float], None],
    *,
    stall_timeout_sec: float = FFMPEG_STALL_TIMEOUT_SEC,
) -> None:
    with _lock:
        if render_id in _cancelled:
            raise RenderCancelled()
    full = [cmd[0], "-nostdin", "-hide_banner", "-nostats", "-progress", "pipe:1", *cmd[1:]]
    max_step_sec = max(240.0, (max(0, duration_ms) / 1000.0) * 8.0 + 180.0)
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            full,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=err,
            text=True,
            bufsize=1,
        )
        with _lock:
            _procs[render_id] = proc

        line_queue: queue.Queue[str | None] = queue.Queue(maxsize=512)

        def _pump_stdout() -> None:
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    line_queue.put(raw_line)
            except Exception:  # noqa: BLE001
                pass
            finally:
                line_queue.put(None)

        reader = threading.Thread(target=_pump_stdout, daemon=True)
        reader.start()

        started_at = time.monotonic()
        last_activity = started_at
        eof = False

        try:
            while not eof or proc.poll() is None:
                with _lock:
                    if render_id in _cancelled:
                        _terminate_proc(proc)
                        raise RenderCancelled()

                now = time.monotonic()
                if now - last_activity > stall_timeout_sec:
                    _terminate_proc(proc)
                    err.seek(0)
                    tail = err.read().decode("utf-8", errors="ignore").strip().splitlines()[-8:]
                    raise RuntimeError(
                        f"ffmpeg 连续 {int(stall_timeout_sec)} 秒无输出卡死，已自动终止"
                        + (f"：{' | '.join(tail)}" if tail else "")
                    )
                if now - started_at > max_step_sec:
                    _terminate_proc(proc)
                    raise RuntimeError(f"ffmpeg 单步处理超过 {int(max_step_sec)} 秒上限，已中止")

                try:
                    item = line_queue.get(timeout=0.5)
                except queue.Empty:
                    if eof and proc.poll() is not None:
                        break
                    continue

                if item is None:
                    eof = True
                    continue

                last_activity = time.monotonic()
                if item.startswith("out_time_us=") or item.startswith("out_time_ms="):
                    us = _int(item.split("=", 1)[1].strip(), 0) or 0
                    if duration_ms > 0:
                        on_progress(max(0.0, min(1.0, us / 1000.0 / duration_ms)))
                elif item.strip() == "progress=end":
                    on_progress(1.0)

            code = proc.wait(timeout=10)
        finally:
            with _lock:
                _procs.pop(render_id, None)
            if proc.poll() is None:
                _terminate_proc(proc)
        with _lock:
            if render_id in _cancelled:
                raise RenderCancelled()
        if code != 0:
            err.seek(0)
            tail = err.read().decode("utf-8", errors="ignore").strip().splitlines()[-8:]
            raise RuntimeError("ffmpeg 处理失败：" + (" | ".join(tail) or f"退出码 {code}"))


def _segment_cmd(
    clip: dict[str, Any], src: str, info: dict[str, Any], out: str, w: int, h: int, fps: int,
    fit: str, bg: str, duration_ms: int,
) -> list[str]:
    dur = f"{duration_ms / 1000:.3f}"
    color_chain = _color_filters(clip.get("color"))
    kb = clip.get("ken_burns") or {}

    if clip["media_type"] == "image":
        if kb.get("enabled"):
            inputs = ["-i", src]
            kb_w, kb_h = _even(w * 1.25), _even(h * 1.25)
            vf_parts = [
                _fit_filter(fit, kb_w, kb_h, bg),
                "setsar=1",
                _zoompan_filter(kb, w, h, fps, duration_ms),
                *color_chain,
                "format=yuv420p",
            ]
        else:
            inputs = ["-loop", "1", "-framerate", str(fps), "-t", dur, "-i", src]
            vf_parts = [_fit_filter(fit, w, h, bg), "setsar=1", f"fps={fps}", *color_chain, "format=yuv420p"]
        vf = ",".join(vf_parts)
        inputs += ["-f", "lavfi", "-t", dur, "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        af = f"[1:a]{AUDIO_FORMAT}[a]"
    else:
        start_s = f"{(clip.get('trim_start_ms') or 0) / 1000:.3f}"
        raw_span_s = max(MIN_CLIP_MS, ((clip.get("trim_end_ms") or info.get("duration_ms") or 5000) - (clip.get("trim_start_ms") or 0))) / 1000.0
        inputs = ["-ss", start_s, "-t", f"{raw_span_s:.3f}", "-i", src]
        speed = _float(clip.get("speed"), 1.0, 0.25, 4.0)
        freeze_ms = int(clip.get("freeze_frame_ms") or 0)
        vf_parts = [_fit_filter(fit, w, h, bg), "setsar=1"]
        if clip.get("reverse"):
            vf_parts.append("reverse")
        if abs(speed - 1.0) > 0.001:
            vf_parts.append(f"setpts=(PTS-STARTPTS)/{speed:.4f}")
        vf_parts.append(f"fps={fps}")
        vf_parts.extend(color_chain)
        pad_s = (freeze_ms / 1000.0 + 1.0) if freeze_ms > 0 else 1.0
        vf_parts.append(f"tpad=stop_mode=clone:stop_duration={pad_s:.3f}")
        vf_parts.append("format=yuv420p")
        vf = ",".join(vf_parts)

        use_source_audio = (
            info.get("has_audio")
            and not clip.get("muted")
            and clip.get("volume", 1.0) > 0
        )
        inputs += ["-f", "lavfi", "-t", dur, "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        if use_source_audio:
            af_parts = [AUDIO_FORMAT]
            if clip.get("reverse"):
                af_parts.append("areverse")
            af_parts.extend(_atempo_chain(speed))
            af_parts.append(f"volume={clip.get('volume', 1.0):.3f}")
            af_parts.append("apad")
            af = f"[0:a]{','.join(af_parts)}[a]"
        else:
            af = f"[1:a]{AUDIO_FORMAT}[a]"

    return [
        "ffmpeg", "-y", "-v", "error", "-threads", "2", *inputs,
        "-filter_complex", f"[0:v]{vf}[v];{af}",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-r", str(fps), "-video_track_timescale", "90000",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-max_muxing_queue_size", "1024",
        "-t", dur, out,
    ]


def _concat_list_line(path: str) -> str:
    return "file '" + path.replace("\\", "/").replace("'", "'\\''") + "'\n"


def _ass_color(hex_rgb: str, alpha_0_to_255: int = 0) -> str:
    """#RRGGBB + ASS Alpha(0不透明..255全透) -> &HAABBGGRR."""
    h = hex_rgb.lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    rr, gg, bb = h[0:2], h[2:4], h[4:6]
    aa = f"{max(0, min(255, int(alpha_0_to_255))):02X}"
    return f"&H{aa}{bb}{gg}{rr}".upper()


def _ass_time(ms: int) -> str:
    total_cs = max(0, int(round(ms / 10.0)))
    cs = total_cs % 100
    sec = (total_cs // 100) % 60
    mins = (total_cs // 6000) % 60
    hrs = total_cs // 360000
    return f"{hrs}:{mins:02d}:{sec:02d}.{cs:02d}"


def _overlay_pixel_rect(ov: dict[str, Any], frame_w: int, frame_h: int, *, even: bool = False, min_size: int = 8) -> tuple[int, int, int, int]:
    rw = max(min_size, int(round(float(ov.get("w") or 0.25) * frame_w)))
    rh = max(min_size, int(round(float(ov.get("h") or 0.18) * frame_h)))
    if even:
        rw = max(min_size, (rw // 2) * 2)
        rh = max(min_size, (rh // 2) * 2)
    rw = min(frame_w, rw)
    rh = min(frame_h, rh)
    rx = max(0, min(frame_w - rw, int(round(float(ov.get("x") or 0.0) * frame_w))))
    ry = max(0, min(frame_h - rh, int(round(float(ov.get("y") or 0.0) * frame_h))))
    return rx, ry, rw, rh


def build_ass_subtitles(
    subtitles: list[dict[str, Any]], w: int, h: int, text_overlays: list[dict[str, Any]] | None = None
) -> str:
    """将时间轴字幕与自由位置文字叠加层生成为精确等比坐标的 .ass 文本，使用 Noto Sans CJK SC。"""
    scale = min(w, h) / 540.0
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {w}",
        f"PlayResY: {h}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,Noto Sans CJK SC,{int(round(32 * scale))},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
        "-1,0,0,0,100,100,0,0,1,2,0,2,24,24,40,1",
        f"Style: Boxed,Noto Sans CJK SC,{int(round(32 * scale))},&H00FFFFFF,&H000000FF,&H80000000,&H80000000,"
        "-1,0,0,0,100,100,0,0,3,8,0,2,24,24,40,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for ov in text_overlays or []:
        text = str(ov.get("text") or "").replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
        if not text.strip():
            continue
        fs = max(14, int(round(float(ov.get("font_size") or 40) * scale)))
        txt_alpha = int(round((1.0 - _float(ov.get("opacity"), 1.0, 0.05, 1.0)) * 255))
        primary = _ass_color(str(ov.get("color") or "#FFFFFF"), txt_alpha)
        bg_op = float(ov.get("bg_opacity") or 0.0)
        stroke_w = float(ov.get("stroke_width") if ov.get("stroke_width") is not None else 2.0)
        cx = int(round((float(ov.get("x") or 0.0) + float(ov.get("w") or 0.3) / 2.0) * w))
        cy = int(round((float(ov.get("y") or 0.0) + float(ov.get("h") or 0.14) / 2.0) * h))
        if bg_op > 0.05:
            style_name = "Boxed"
            box_alpha = int(round((1.0 - max(0.0, min(1.0, bg_op))) * 255))
            outline_col = _ass_color(str(ov.get("bg_color") or "#000000"), box_alpha)
            bord = max(6, int(round(10 * scale)))
        else:
            style_name = "Default"
            outline_col = _ass_color(str(ov.get("stroke_color") or "#000000"), txt_alpha)
            bord = round(stroke_w * scale, 1)
        override = f"{{\\an5\\pos({cx},{cy})\\fs{fs}\\c{primary}\\3c{outline_col}\\bord{bord}}}"
        lines.append(
            f"Dialogue: 0,{_ass_time(int(ov['start_ms']))},{_ass_time(int(ov['end_ms']))},{style_name},,0,0,0,,{override}{text}"
        )

    for clip in subtitles:
        text = str(clip.get("text") or "").replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")
        if not text.strip():
            continue
        st = clip.get("style") or {}
        fs = max(14, int(round(float(st.get("font_size") or 32) * scale)))
        primary = _ass_color(str(st.get("color") or "#FFFFFF"), 0)
        bg_op = float(st.get("bg_opacity") or 0.0)
        stroke_w = float(st.get("stroke_width") if st.get("stroke_width") is not None else 2.0)
        y_px = int(round(h * float(st.get("y_percent") or 86.0) / 100.0))
        x_px = w // 2
        if bg_op > 0.05:
            style_name = "Boxed"
            box_alpha = int(round((1.0 - max(0.0, min(1.0, bg_op))) * 255))
            outline_col = _ass_color("#000000", box_alpha)
            bord = max(4, int(round(8 * scale)))
        else:
            style_name = "Default"
            outline_col = _ass_color(str(st.get("stroke_color") or "#000000"), 0)
            bord = round(stroke_w * scale, 1)
        override = f"{{\\an2\\pos({x_px},{y_px})\\fs{fs}\\c{primary}\\3c{outline_col}\\bord{bord}}}"
        lines.append(
            f"Dialogue: 1,{_ass_time(int(clip['start_ms']))},{_ass_time(int(clip['end_ms']))},{style_name},,0,0,0,,{override}{text}"
        )
    return "\n".join(lines) + "\n"


def _escape_ass_filter_path(path: str) -> str:
    return path.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _compose_transitions_cmd(
    segments: list[str], placed: list[dict[str, Any]], out: str, fps: int,
    actual_durs_ms: list[int] | None = None,
) -> tuple[list[str], int]:
    """构建带转场的 xfade/acrossfade + concat filter_complex。"""
    inputs: list[str] = []
    for seg in segments:
        inputs += ["-i", seg]

    seg_durs = [
        max(MIN_CLIP_MS, int(actual_durs_ms[i])) if actual_durs_ms and i < len(actual_durs_ms) and actual_durs_ms[i] > 0
        else int(placed[i]["duration_ms"])
        for i in range(len(placed))
    ]

    groups: list[list[int]] = []
    cur_group: list[int] = [0]
    for i in range(len(placed) - 1):
        if placed[i]["transition_overlap_ms"] > 0:
            cur_group.append(i + 1)
        else:
            groups.append(cur_group)
            cur_group = [i + 1]
    groups.append(cur_group)

    chains: list[str] = []
    for i in range(len(segments)):
        chains.append(f"[{i}:v]settb=1/90000,setpts=PTS-STARTPTS,fps={fps}[sv_{i}]")
        chains.append(f"[{i}:a]asetpts=PTS-STARTPTS[sa_{i}]")

    group_pairs: list[tuple[str, str]] = []
    total_ms = 0
    for g_idx, grp in enumerate(groups):
        if len(grp) == 1:
            idx = grp[0]
            group_pairs.append((f"[sv_{idx}]", f"[sa_{idx}]"))
            total_ms += seg_durs[idx]
            continue
        cur_v = f"[sv_{grp[0]}]"
        cur_a = f"[sa_{grp[0]}]"
        accumulated_ms = seg_durs[grp[0]]
        for step, seg_idx in enumerate(grp[1:], start=1):
            prev_idx = grp[step - 1]
            req_ov = placed[prev_idx]["transition_overlap_ms"]
            ov_ms = min(req_ov, max(150, accumulated_ms - 100), max(150, seg_durs[seg_idx] - 100))
            tr_type = (placed[prev_idx]["clip"].get("transition_out") or {}).get("type") or "crossfade"
            xfade_name = XFADE_MAP.get(tr_type, "fade")
            offset_ms = max(0, accumulated_ms - ov_ms)
            offset_s = offset_ms / 1000.0
            dur_s = ov_ms / 1000.0
            next_v = f"[vg_{g_idx}_{step}]"
            next_a = f"[ag_{g_idx}_{step}]"
            chains.append(f"{cur_v}[sv_{seg_idx}]xfade=transition={xfade_name}:duration={dur_s:.3f}:offset={offset_s:.3f}{next_v}")
            chains.append(f"{cur_a}[sa_{seg_idx}]acrossfade=d={dur_s:.3f}:c1=tri:c2=tri{next_a}")
            cur_v, cur_a = next_v, next_a
            accumulated_ms = offset_ms + seg_durs[seg_idx]
        total_ms += accumulated_ms
        fixed_v = f"[vf_{g_idx}]"
        chains.append(f"{cur_v}fps={fps},format=yuv420p{fixed_v}")
        group_pairs.append((fixed_v, cur_a))

    if len(group_pairs) == 1:
        v_map, a_map = group_pairs[0]
    else:
        concat_inputs = "".join(f"{v}{a}" for v, a in group_pairs)
        chains.append(f"{concat_inputs}concat=n={len(group_pairs)}:v=1:a=1[vmain][amain]")
        v_map, a_map = "[vmain]", "[amain]"

    total_ms = max(total_ms, int(placed[-1]["end_ms"]))
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-threads", "2", *inputs,
        "-filter_complex", ";".join(chains),
        "-map", v_map, "-map", a_map,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-r", str(fps), "-video_track_timescale", "90000",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-max_muxing_queue_size", "1024",
        "-movflags", "+faststart", out,
    ]
    return cmd, total_ms


def render_timeline_file(
    render_id: int, snapshot: dict[str, Any], options: dict[str, Any], resolve_path: Callable[[int], str],
    workdir: str, report: Callable[[int], None],
) -> tuple[str, int, int, int]:
    """按快照渲染成片（含转场/变速倒放定格/运镜调色/多轨混音/ASS 字幕烧录）。"""
    data = normalize_timeline(snapshot)
    clips = data["video_clips"]
    fps = int(options.get("fps") or 30)
    bg = data["canvas"]["background_color"]
    canvas_fit = data["canvas"]["fit_mode"]

    report(3)
    unique_paths: dict[int, str] = {}
    for clip in clips:
        rid = int(clip["resource_id"])
        if rid not in unique_paths:
            unique_paths[rid] = resolve_path(rid)
    if len(unique_paths) <= 1:
        probe_by_rid = {rid: _probe(path) for rid, path in unique_paths.items()}
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(unique_paths))) as probe_pool:
            probe_by_rid = {
                rid: fut.result()
                for rid, fut in {rid: probe_pool.submit(_probe, path) for rid, path in unique_paths.items()}.items()
            }
    probes: list[dict[str, Any]] = [probe_by_rid[int(clip["resource_id"])] for clip in clips]
    report(5)
    first_dims = next(((p["width"], p["height"]) for p in probes if p.get("width") and p.get("height")), None)
    w, h = output_size(str(options.get("aspect_ratio") or "16:9"), str(options.get("resolution_preset") or "1080p"), first_dims)

    for clip, info in zip(clips, probes):
        if clip["media_type"] == "image":
            continue
        src_ms = info.get("duration_ms") or clip.get("source_duration_ms")
        start = int(clip.get("trim_start_ms") or 0)
        end = clip.get("trim_end_ms")
        end = int(end) if end is not None else (src_ms or start + IMAGE_DEFAULT_MS)
        if src_ms:
            end = min(end, src_ms)
            start = min(start, max(0, src_ms - MIN_CLIP_MS))
        clip["trim_start_ms"] = start
        clip["trim_end_ms"] = max(start + MIN_CLIP_MS, end)

    placed = compute_video_layout(clips)
    total_ms = int(placed[-1]["end_ms"]) if placed else 0
    has_transitions = any(p["transition_overlap_ms"] > 0 for p in placed)

    audio_jobs: list[dict[str, Any]] = []
    for track in data["audio_tracks"]:
        if track.get("muted") or track.get("volume", 1.0) <= 0:
            continue
        for clip in track["clips"]:
            if clip.get("volume", 1.0) <= 0 or clip["start_ms"] >= total_ms:
                continue
            audio_jobs.append({**clip, "gain": track.get("volume", 1.0) * clip.get("volume", 1.0)})

    subtitles = [s for s in (data.get("subtitle_clips") or []) if s["start_ms"] < total_ms]
    overlays = [o for o in (data.get("overlay_clips") or []) if o["start_ms"] < total_ms]
    mosaic_overlays = [o for o in overlays if o["kind"] == "mosaic"]
    sticker_overlays = [o for o in overlays if o["kind"] == "sticker" and o.get("resource_id")]
    text_overlays = [o for o in overlays if o["kind"] == "text" and o.get("text")]
    has_video_overlays = bool(mosaic_overlays or sticker_overlays or text_overlays)
    has_post_mix = bool(audio_jobs or subtitles or has_video_overlays)
    seg_weight = 0.72 if has_post_mix else (0.80 if has_transitions else 0.96)
    done_ms = 0
    sum_seg_ms = max(1, sum(p["duration_ms"] for p in placed))
    segments: list[str] = []

    for i, (p, info) in enumerate(zip(placed, probes)):
        clip = p["clip"]
        dur = p["duration_ms"]
        out = os.path.join(workdir, f"seg_{i:04d}.mp4")
        fit = canvas_fit if clip.get("fit_mode") in (None, "inherit") else clip["fit_mode"]
        cmd = _segment_cmd(clip, resolve_path(clip["resource_id"]), info, out, w, h, fps, fit, bg, dur)
        base = done_ms

        def seg_progress(frac: float, base: int = base, dur: int = dur) -> None:
            report(5 + int((seg_weight * 100 - 5) * (base + frac * dur) / sum_seg_ms))

        _run_ffmpeg(render_id, cmd, dur, seg_progress)
        segments.append(out)
        done_ms += dur
        report(5 + int((seg_weight * 100 - 5) * done_ms / sum_seg_ms))

    main_out = os.path.join(workdir, "main.mp4")
    if has_transitions:
        actual_seg_durs = [int((_probe(seg).get("duration_ms") or p["duration_ms"])) for seg, p in zip(segments, placed)]
        xf_cmd, actual_total_ms = _compose_transitions_cmd(segments, placed, main_out, fps, actual_durs_ms=actual_seg_durs)
        total_ms = actual_total_ms
        _run_ffmpeg(
            render_id, xf_cmd, total_ms,
            lambda frac: report(int(seg_weight * 100 + frac * ((0.84 if has_post_mix else 0.96) - seg_weight) * 100)),
        )
    else:
        list_file = os.path.join(workdir, "concat.txt")
        with open(list_file, "w", encoding="utf-8") as f:
            for seg in segments:
                f.write(_concat_list_line(seg))
        _run_ffmpeg(render_id, ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", list_file,
                                "-c", "copy", "-movflags", "+faststart", main_out], total_ms, lambda _f: None)

    if not has_post_mix:
        return main_out, w, h, total_ms

    inputs: list[str] = ["-i", main_out]
    chains: list[str] = []

    if audio_jobs:
        chains.append("[0:a]anull[a0]")
        labels = ["[a0]"]
        for k, clip in enumerate(audio_jobs, start=1):
            start_s = (clip.get("trim_start_ms") or 0) / 1000.0
            avail = total_ms - clip["start_ms"]
            clip_ms = avail if clip.get("trim_end_ms") is None else min(avail, clip["trim_end_ms"] - (clip.get("trim_start_ms") or 0))
            clip_ms = max(MIN_CLIP_MS, int(clip_ms))
            clip_s = clip_ms / 1000.0
            inputs += ["-ss", f"{start_s:.3f}", "-t", f"{clip_s:.3f}", "-i", resolve_path(clip["resource_id"])]
            af_parts = [AUDIO_FORMAT]
            fade_in_s = min((clip.get("fade_in_ms") or 0) / 1000.0, clip_s * 0.48)
            fade_out_s = min((clip.get("fade_out_ms") or 0) / 1000.0, clip_s * 0.48)
            if fade_in_s > 0.02:
                af_parts.append(f"afade=t=in:st=0:d={fade_in_s:.3f}")
            if fade_out_s > 0.02:
                af_parts.append(f"afade=t=out:st={max(0.0, clip_s - fade_out_s):.3f}:d={fade_out_s:.3f}")
            delay = int(clip["start_ms"])
            af_parts.append(f"volume={clip['gain']:.3f}")
            if delay > 0:
                af_parts.append(f"adelay={delay}|{delay}")
            chains.append(f"[{k}:a]{','.join(af_parts)}[a{k}]")
            labels.append(f"[a{k}]")
        chains.append(
            f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95[aout]"
        )
        a_map = "[aout]"
    else:
        a_map = "0:a"

    v_cur = "[0:v]"
    for m_idx, mos in enumerate(mosaic_overlays):
        rx, ry, rw, rh = _overlay_pixel_rect(mos, w, h, even=True, min_size=8)
        s_sec = max(0.0, mos["start_ms"] / 1000.0)
        e_sec = min(total_ms / 1000.0, mos["end_ms"] / 1000.0)
        if e_sec <= s_sec:
            continue
        base_lbl = f"[vb_{m_idx}]"
        src_lbl = f"[vms_{m_idx}]"
        mos_lbl = f"[vm_{m_idx}]"
        out_lbl = f"[vmout_{m_idx}]"
        chains.append(f"{v_cur}split=2{base_lbl}{src_lbl}")
        block_px = max(4, int(round(float(mos.get("intensity") or 18) * min(w, h) / 540.0)))
        if mos.get("mosaic_mode") == "blur":
            rad = max(2, min(40, block_px))
            chains.append(f"{src_lbl}crop={rw}:{rh}:{rx}:{ry},boxblur=luma_radius={rad}:luma_power=2{mos_lbl}")
        else:
            dw = max(2, rw // block_px)
            dh = max(2, rh // block_px)
            chains.append(
                f"{src_lbl}crop={rw}:{rh}:{rx}:{ry},scale={dw}:{dh}:flags=neighbor,scale={rw}:{rh}:flags=neighbor{mos_lbl}"
            )
        chains.append(
            f"{base_lbl}{mos_lbl}overlay=x={rx}:y={ry}:enable='between(t,{s_sec:.3f},{e_sec:.3f})'{out_lbl}"
        )
        v_cur = out_lbl

    sticker_in_base = len(audio_jobs) + 1
    for s_idx, st in enumerate(sticker_overlays):
        st_path = resolve_path(int(st["resource_id"]))
        in_idx = sticker_in_base + s_idx
        inputs += ["-loop", "1", "-framerate", "1", "-t", f"{total_ms / 1000:.3f}", "-i", st_path]
        rx, ry, rw, rh = _overlay_pixel_rect(st, w, h, even=False, min_size=4)
        s_sec = max(0.0, st["start_ms"] / 1000.0)
        e_sec = min(total_ms / 1000.0, st["end_ms"] / 1000.0)
        op = _float(st.get("opacity"), 1.0, 0.05, 1.0)
        st_lbl = f"[vst_{s_idx}]"
        out_lbl = f"[vsout_{s_idx}]"
        st_chain = f"[{in_idx}:v]scale={rw}:{rh},format=rgba"
        if op < 0.995:
            st_chain += f",colorchannelmixer=aa={op:.3f}"
        chains.append(f"{st_chain}{st_lbl}")
        chains.append(
            f"{v_cur}{st_lbl}overlay=x={rx}:y={ry}:enable='between(t,{s_sec:.3f},{e_sec:.3f})'{out_lbl}"
        )
        v_cur = out_lbl

    if subtitles or text_overlays:
        ass_path = os.path.join(workdir, "subtitles.ass")
        with open(ass_path, "w", encoding="utf-8") as sf:
            sf.write(build_ass_subtitles(subtitles, w, h, text_overlays=text_overlays))
        chains.append(f"{v_cur}ass='{_escape_ass_filter_path(ass_path)}',format=yuv420p[vout]")
        v_cur = "[vout]"
    elif v_cur != "[0:v]":
        chains.append(f"{v_cur}format=yuv420p[vout]")
        v_cur = "[vout]"

    if v_cur == "[vout]":
        v_map = "[vout]"
        v_codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
    else:
        v_map = "0:v"
        v_codec = ["-c:v", "copy"]

    a_codec = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"] if audio_jobs else ["-c:a", "copy"]
    final_out = os.path.join(workdir, "final.mp4")
    start_p = 84 if has_post_mix and has_transitions else int(seg_weight * 100)
    report(start_p)
    _run_ffmpeg(
        render_id,
        ["ffmpeg", "-y", "-v", "error", "-threads", "2", *inputs, "-filter_complex", ";".join(chains),
         "-map", v_map, "-map", a_map, *v_codec, *a_codec,
         "-max_muxing_queue_size", "1024",
         "-t", f"{total_ms / 1000:.3f}", "-movflags", "+faststart", final_out],
        total_ms,
        lambda frac: report(int(start_p + frac * (97 - start_p))),
    )
    return final_out, w, h, total_ms


def _safe_filename(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", text).strip(" ._")
    return cleaned[:80] or "剪辑成片"


def run_render_job(render_id: int) -> None:
    from app.db import SessionLocal
    from app.services import resource_service
    from app.services.resource_folder_service import ensure_upload_folder
    from app.storage.local_fs import get_storage

    workdir = tempfile.mkdtemp(prefix=f"timeline_{render_id}_")
    try:
        # 短会话 1：置 running 并提取快照/选项，随后释放 DB 连接进行长耗时 FFmpeg 渲染
        with SessionLocal() as db:
            job = db.get(FreeCanvasTimelineRender, render_id)
            if not job or job.status != "queued":
                return
            with _lock:
                if job.id in _cancelled:
                    job.status = "cancelled"
                    job.finished_at = _now()
                    db.commit()
                    _publish(job)
                    return
            job.status = "running"
            job.started_at = _now()
            job.progress = 1
            db.commit()
            _publish(job)
            job_id = job.id
            board_id = job.board_id
            timeline_id = job.timeline_id
            owner_id = job.user_id
            snapshot_json = dict(job.snapshot_json or {})
            export_options = dict(job.export_options or {})
            board = db.get(FreeCanvasBoard, board_id)
            board_title = board.title if board else "画布"

        storage = get_storage()
        path_cache: dict[int, str] = {}

        def resolve_path(rid: int) -> str:
            if rid not in path_cache:
                with SessionLocal() as rdb:
                    r = rdb.get(Resource, rid)
                    if not r or r.deleted_at is not None or not storage.exists(r.storage_key):
                        raise RuntimeError(f"素材 #{rid} 文件不存在")
                    path_cache[rid] = storage.abs_path(r.storage_key)
            return path_cache[rid]

        last = {"p": 1, "t": 0.0}

        def report(p: int) -> None:
            p = max(1, min(99, p))
            now = time.monotonic()
            if p <= last["p"] or (p - last["p"] < 2 and now - last["t"] < 0.8):
                return
            last.update(p=p, t=now)
            try:
                with SessionLocal() as pdb:
                    p_job = pdb.get(FreeCanvasTimelineRender, render_id)
                    if not p_job:
                        return
                    p_job.progress = p
                    pdb.commit()
                    _publish(p_job)
            except Exception:  # noqa: BLE001
                return

        out_path, w, h, total_ms = render_timeline_file(
            job_id, snapshot_json, export_options, resolve_path, workdir, report,
        )

        # 纯磁盘/CPU 阶段（无 DB 连接占用）：计算哈希、写盘、生成缩略图
        hasher = hashlib.sha256()
        with open(out_path, "rb") as f_hash:
            while chunk := f_hash.read(1024 * 1024):
                hasher.update(chunk)
        sha = hasher.hexdigest()
        title = f"{board_title}-{export_options.get('title') or '剪辑'}"
        filename = f"{_safe_filename(title)}_{sha[:8]}.mp4"
        key = f"resources/{datetime.now(timezone.utc):%Y-%m}/{sha[:16]}/{filename}"
        with open(out_path, "rb") as fh:
            storage.save_file(fh, key)
        thumb_key = None
        try:
            thumb = resource_service.build_video_thumbnail(out_path)
            thumb_key = resource_service.thumbnail_storage_key(key)
            storage.save_bytes(thumb, thumb_key)
        except Exception:  # noqa: BLE001
            thumb_key = None
        out_size = os.path.getsize(out_path)

        # 短会话 2：登记资源并标记完成
        with SessionLocal() as db:
            job = db.get(FreeCanvasTimelineRender, render_id)
            if not job:
                return
            resource = Resource(
                owner_id=owner_id,
                folder_id=ensure_upload_folder(db, owner_id).id if owner_id else None,
                media_type="video",
                direction="output",
                filename=filename,
                mime="video/mp4",
                size=out_size,
                sha256=sha,
                storage_key=key,
                thumb_key=thumb_key,
                width=w,
                height=h,
                duration=max(1, round(total_ms / 1000)),
                visibility="private",
                meta={"timeline_export": {"board_id": board_id, "timeline_id": timeline_id, "render_id": job_id}},
            )
            db.add(resource)
            db.flush()
            job.output_resource_id = resource.id
            job.status = "completed"
            job.progress = 100
            job.finished_at = _now()
            db.commit()
            _publish(job)
    except RenderCancelled:
        with SessionLocal() as db:
            job = db.get(FreeCanvasTimelineRender, render_id)
            if job:
                job.status = "cancelled"
                job.finished_at = _now()
                db.commit()
                _publish(job)
    except Exception as exc:  # noqa: BLE001
        logger.exception("timeline render %s failed", render_id)
        with SessionLocal() as db:
            job = db.get(FreeCanvasTimelineRender, render_id)
            if job:
                job.status = "failed"
                job.error_message = str(exc)[:2000]
                job.finished_at = _now()
                db.commit()
                _publish(job)
    finally:
        with _lock:
            _cancelled.discard(render_id)
        shutil.rmtree(workdir, ignore_errors=True)
