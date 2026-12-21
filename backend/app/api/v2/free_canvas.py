"""V5 自由画布 API（RFC §13.2）：boards / nodes+edges 批量 / labels。默认关闭（v5_canvas_enabled）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.config import settings
from app.core.deps import CurrentUser, DBSession
from app.short_drama import free_canvas_service as svc
from app.short_drama.project_service import ProjectNotFoundError

router = APIRouter(prefix="/free-canvas", tags=["v2-free-canvas"])


def _require_canvas() -> None:
    if not settings.v5_canvas_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "自由画布模块当前未启用")


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, (svc.BoardNotFoundError, ProjectNotFoundError)):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, (svc.BoardConflictError, svc.LabelConflictError)):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, svc.ValidationError):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


class BoardCreateIn(BaseModel):
    title: str = ""
    episode_id: int | None = None
    viewport: dict[str, Any] | None = None


class BoardPatchIn(BaseModel):
    title: str | None = None
    viewport: dict[str, Any] | None = None
    lock_version: int | None = None


class BoardViewportIn(BaseModel):
    viewport: dict[str, Any]


class LabelCreateIn(BaseModel):
    name: str
    color: str | None = None


class NodeUpsertIn(BaseModel):
    id: int | None = None
    restore: bool = False
    kind: str
    pos_x: float = 0.0
    pos_y: float = 0.0
    width: float | None = None
    height: float | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    label_ids: list[int] = Field(default_factory=list)


class EdgeUpsertIn(BaseModel):
    id: int | None = None
    from_node_id: int
    from_port: str = "out"
    to_node_id: int
    to_port: str = "in"


class DeltaIn(BaseModel):
    lock_version: int | None = None
    upsert_nodes: list[NodeUpsertIn] = Field(default_factory=list)
    remove_node_ids: list[int] = Field(default_factory=list)
    upsert_edges: list[EdgeUpsertIn] = Field(default_factory=list)
    remove_edge_ids: list[int] = Field(default_factory=list)


# ---- boards ----

@router.get("/ensure-project")
def ensure_project(user: CurrentUser, db: DBSession) -> dict[str, Any]:
    """独立画布入口（m05057）：返回用户的"个人画布"承载项目，没有则自动创建。"""
    _require_canvas()
    project = svc.ensure_project(db, user.id)
    return {"id": project.id, "name": project.name}


@router.get("/projects/{project_id}/boards")
def list_boards(project_id: int, user: CurrentUser, db: DBSession) -> list[dict[str, Any]]:
    _require_canvas()
    try:
        return svc.list_boards(db, user.id, project_id)
    except ProjectNotFoundError as exc:
        raise _translate(exc) from exc


@router.post("/projects/{project_id}/boards", status_code=201)
def create_board(project_id: int, body: BoardCreateIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        board = svc.create_board(db, user.id, project_id, title=body.title, episode_id=body.episode_id, viewport=body.viewport)
    except ProjectNotFoundError as exc:
        raise _translate(exc) from exc
    except svc.ValidationError as exc:
        raise _translate(exc) from exc
    return _board_payload(db, user.id, board.id)


@router.get("/boards/{board_id}")
def get_board(board_id: int, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        return svc.board_out(svc.get_board(db, user.id, board_id))
    except (svc.BoardNotFoundError, ProjectNotFoundError) as exc:
        raise _translate(exc) from exc


@router.patch("/boards/{board_id}")
def patch_board(board_id: int, body: BoardPatchIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        board = svc.patch_board(
            db, user.id, board_id,
            lock_version=body.lock_version, title=body.title, viewport=body.viewport,
        )
    except (svc.BoardNotFoundError, svc.BoardConflictError, ProjectNotFoundError) as exc:
        raise _translate(exc) from exc
    return svc.board_out(board)


@router.patch("/boards/{board_id}/viewport")
def patch_board_viewport(board_id: int, body: BoardViewportIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    """轻量保存画布视口，不重传整板、不抬升 lock_version。"""
    _require_canvas()
    try:
        return svc.update_viewport(db, user.id, board_id, body.viewport)
    except (svc.BoardNotFoundError, ProjectNotFoundError) as exc:
        raise _translate(exc) from exc


@router.delete("/boards/{board_id}", status_code=204, response_model=None)
def delete_board(board_id: int, user: CurrentUser, db: DBSession) -> None:
    _require_canvas()
    try:
        svc.delete_board(db, user.id, board_id)
    except (svc.BoardNotFoundError, ProjectNotFoundError) as exc:
        raise _translate(exc) from exc


def _board_payload(db: DBSession, owner_id: int, board_id: int) -> dict[str, Any]:
    return svc.board_out(svc.get_board(db, owner_id, board_id))


class RunIn(BaseModel):
    lock_version: int | None = None
    node_ids: list[int] = Field(default_factory=list)


@router.post("/boards/{board_id}/run")
def run_board(board_id: int, body: RunIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    """选中的生成节点 → 平台批次（100% 先入平台队列）；产物完成后回写为 content 节点。"""
    _require_canvas()
    from app.short_drama import free_canvas_run

    try:
        summary = free_canvas_run.run_nodes(db, user.id, board_id, body.node_ids, lock_version=body.lock_version)
    except (svc.BoardNotFoundError, svc.BoardConflictError, svc.ValidationError) as exc:
        raise _translate(exc) from exc
    except ProjectNotFoundError as exc:
        raise _translate(exc) from exc
    return summary


# ---- nodes / edges 批量 ----

@router.post("/boards/{board_id}/nodes/{node_id}/first-frame")
def extract_first_frame(board_id: int, node_id: int, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    """视频 content 节点 → 截取首帧为新图片资源 + 新 content 节点。"""
    _require_canvas()
    from app.short_drama import free_canvas_run

    try:
        return free_canvas_run.extract_first_frame(db, user.id, board_id, node_id)
    except (svc.BoardNotFoundError, svc.ValidationError, ProjectNotFoundError) as exc:
        raise _translate(exc) from exc


@router.post("/boards/{board_id}/nodes/{node_id}/tail-frame")
def extract_tail_frame(board_id: int, node_id: int, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    """视频 content 节点 → 截取尾帧为新图片资源 + 新 content 节点（m05771-1）。"""
    _require_canvas()
    from app.short_drama import free_canvas_run

    try:
        return free_canvas_run.extract_tail_frame(db, user.id, board_id, node_id)
    except (svc.BoardNotFoundError, svc.ValidationError, ProjectNotFoundError) as exc:
        raise _translate(exc) from exc


@router.post("/boards/{board_id}/delta")
def apply_delta(board_id: int, body: DeltaIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        board = svc.apply_delta(
            db, user.id, board_id,
            lock_version=body.lock_version,
            upsert_nodes=[item.model_dump() for item in body.upsert_nodes],
            remove_node_ids=body.remove_node_ids,
            upsert_edges=[item.model_dump() for item in body.upsert_edges],
            remove_edge_ids=body.remove_edge_ids,
        )
    except (svc.BoardNotFoundError, svc.BoardConflictError, svc.ValidationError, ProjectNotFoundError) as exc:
        raise _translate(exc) from exc
    return svc.board_out(board)


# ---- labels ----

@router.get("/projects/{project_id}/labels")
def list_labels(project_id: int, user: CurrentUser, db: DBSession) -> list[dict[str, Any]]:
    _require_canvas()
    try:
        return svc.list_labels(db, user.id, project_id)
    except ProjectNotFoundError as exc:
        raise _translate(exc) from exc


@router.post("/projects/{project_id}/labels", status_code=201)
def create_label(project_id: int, body: LabelCreateIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    _require_canvas()
    try:
        label = svc.create_label(db, user.id, project_id, name=body.name, color=body.color)
    except (svc.LabelConflictError, svc.ValidationError, ProjectNotFoundError) as exc:
        raise _translate(exc) from exc
    return svc.label_out(label)


@router.delete("/projects/{project_id}/labels/{label_id}", status_code=204, response_model=None)
def delete_label(project_id: int, label_id: int, user: CurrentUser, db: DBSession) -> None:
    _require_canvas()
    try:
        svc.delete_label(db, user.id, project_id, label_id)
    except (svc.BoardNotFoundError, ProjectNotFoundError) as exc:
        raise _translate(exc) from exc
