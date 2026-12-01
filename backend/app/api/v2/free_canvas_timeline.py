"""自由画布内置视频剪辑 API：时间轴版本 CRUD + 异步渲染导出（canvas_video_editor_plan §4）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.v2.free_canvas import _require_canvas, _translate
from app.core.deps import CurrentUser, DBSession
from app.short_drama import free_canvas_service as canvas_svc
from app.short_drama import free_canvas_timeline as svc
from app.short_drama.project_service import ProjectNotFoundError

router = APIRouter(prefix="/free-canvas", tags=["v2-free-canvas-timeline"])
_ERRORS = (canvas_svc.FreeCanvasError, ProjectNotFoundError)


class TimelineCreateIn(BaseModel):
    title: str = ""
    duplicate_from_id: int | None = None
    aspect_ratio: str | None = None
    timeline: dict[str, Any] | None = None


class TimelinePatchIn(BaseModel):
    lock_version: int | None = None
    title: str | None = None
    aspect_ratio: str | None = None
    fps: int | None = None
    resolution_preset: str | None = None
    timeline: dict[str, Any] | None = None
    is_default: bool | None = None


class RenderIn(BaseModel):
    lock_version: int | None = None
    resolution_preset: str | None = None
    fps: int | None = None
    write_back_canvas: bool = False


class ImportSubtitlesIn(BaseModel):
    text: str | None = None
    source: str = "text"  # text | episode
    start_ms: int = 0
    end_ms: int | None = None
    replace_existing: bool = False
    style: dict[str, Any] | None = None


@router.get("/boards/{board_id}/timelines")
def list_timelines(board_id: int, user: CurrentUser, db: DBSession) -> list[dict[str, Any]]:
    _require_canvas()
    try:
        return [svc.timeline_out(t) for t in svc.list_timelines(db, user.id, board_id)]
    except _ERRORS as exc:
        raise _translate(exc) from exc


@router.post("/boards/{board_id}/timelines", status_code=201)
def create_timeline(board_id: int, body: TimelineCreateIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        t = svc.create_timeline(db, user.id, board_id, title=body.title, duplicate_from_id=body.duplicate_from_id,
                                aspect_ratio=body.aspect_ratio, timeline=body.timeline)
        return svc.timeline_out(t)
    except _ERRORS as exc:
        raise _translate(exc) from exc


@router.get("/boards/{board_id}/timelines/{timeline_id}")
def get_timeline(board_id: int, timeline_id: int, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        return svc.timeline_out(svc.get_timeline(db, user.id, board_id, timeline_id))
    except _ERRORS as exc:
        raise _translate(exc) from exc


@router.patch("/boards/{board_id}/timelines/{timeline_id}")
def patch_timeline(board_id: int, timeline_id: int, body: TimelinePatchIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        t = svc.patch_timeline(db, user.id, board_id, timeline_id, **body.model_dump())
        return svc.timeline_out(t)
    except _ERRORS as exc:
        raise _translate(exc) from exc


@router.delete("/boards/{board_id}/timelines/{timeline_id}", status_code=204, response_model=None)
def delete_timeline(board_id: int, timeline_id: int, user: CurrentUser, db: DBSession) -> None:
    _require_canvas()
    try:
        svc.delete_timeline(db, user.id, board_id, timeline_id)
    except _ERRORS as exc:
        raise _translate(exc) from exc


@router.post("/boards/{board_id}/timelines/{timeline_id}/render", status_code=202)
def start_render(board_id: int, timeline_id: int, body: RenderIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        job = svc.start_render(db, user, board_id, timeline_id, **body.model_dump())
        db.refresh(job)
        return svc.render_out(job)
    except _ERRORS as exc:
        raise _translate(exc) from exc


@router.get("/boards/{board_id}/timelines/{timeline_id}/renders")
def list_renders(board_id: int, timeline_id: int, user: CurrentUser, db: DBSession) -> list[dict[str, Any]]:
    _require_canvas()
    try:
        return [svc.render_out(r) for r in svc.list_renders(db, user.id, board_id, timeline_id)]
    except _ERRORS as exc:
        raise _translate(exc) from exc


@router.get("/renders/{render_id}")
def get_render(render_id: int, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        return svc.render_out(svc.get_render(db, user.id, render_id))
    except _ERRORS as exc:
        raise _translate(exc) from exc


@router.post("/renders/{render_id}/cancel")
def cancel_render(render_id: int, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        return svc.render_out(svc.cancel_render(db, user.id, render_id))
    except _ERRORS as exc:
        raise _translate(exc) from exc


@router.post("/boards/{board_id}/timelines/{timeline_id}/import-subtitles")
def import_subtitles(
    board_id: int, timeline_id: int, body: ImportSubtitlesIn, user: CurrentUser, db: DBSession
) -> dict[str, Any]:
    _require_canvas()
    try:
        created = svc.import_subtitles(db, user.id, board_id, timeline_id, **body.model_dump())
        t = svc.get_timeline(db, user.id, board_id, timeline_id)
        return {"created": created, "timeline": svc.timeline_out(t)}
    except _ERRORS as exc:
        raise _translate(exc) from exc
