"""V5 自由画布服务层：boards / nodes / edges / labels CRUD 与批量保存（RFC §13.2）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    FreeCanvasBoard,
    FreeCanvasEdge,
    FreeCanvasLabel,
    FreeCanvasNode,
    FreeCanvasNodeLabel,
    ShortDramaProject,
)


class FreeCanvasError(Exception):
    """领域错误基类；路由层翻译为 HTTP 语义。"""


class BoardNotFoundError(FreeCanvasError):
    pass


class BoardConflictError(FreeCanvasError):
    pass


class LabelConflictError(FreeCanvasError):
    pass


class ValidationError(FreeCanvasError):
    pass


def _owned_project(db: Session, owner_id: int, project_id: int) -> ShortDramaProject:
    from app.short_drama import project_service

    return project_service.owned_project(db, owner_id, project_id)


# ---- 序列化 ----

def board_out(board: FreeCanvasBoard) -> dict[str, Any]:
    return {
        "id": board.id,
        "project_id": board.project_id,
        "episode_id": board.episode_id,
        "title": board.title,
        "viewport": board.viewport or {"x": 0, "y": 0, "zoom": 1},
        "lock_version": board.lock_version,
        "nodes": [node_out(n) for n in board.nodes],
        "edges": [edge_out(e) for e in board.edges],
    }


def node_out(node: FreeCanvasNode) -> dict[str, Any]:
    return {
        "id": node.id,
        "kind": node.kind,
        "pos_x": node.pos_x,
        "pos_y": node.pos_y,
        "width": node.width,
        "height": node.height,
        "payload": node.payload or {},
        "label_ids": [label.id for label in node.labels],
    }


def edge_out(edge: FreeCanvasEdge) -> dict[str, Any]:
    return {
        "id": edge.id,
        "from_node_id": edge.from_node_id,
        "from_port": edge.from_port,
        "to_node_id": edge.to_node_id,
        "to_port": edge.to_port,
    }


def label_out(label: FreeCanvasLabel) -> dict[str, Any]:
    return {"id": label.id, "name": label.name, "color": label.color}


# ---- boards ----

def list_boards(db: Session, owner_id: int, project_id: int) -> list[dict[str, Any]]:
    _owned_project(db, owner_id, project_id)
    boards = (
        db.scalars(
            select(FreeCanvasBoard)
            .where(FreeCanvasBoard.project_id == project_id)
            .order_by(FreeCanvasBoard.updated_at.desc(), FreeCanvasBoard.id.desc())
        )
        .unique()
        .all()
    )
    return [
        {
            "id": b.id,
            "project_id": b.project_id,
            "episode_id": b.episode_id,
            "title": b.title,
            "viewport": b.viewport or {"x": 0, "y": 0, "zoom": 1},
            "lock_version": b.lock_version,
        }
        for b in boards
    ]


def create_board(
    db: Session, owner_id: int, project_id: int, *, title: str, episode_id: int | None, viewport: dict | None
) -> FreeCanvasBoard:
    project = _owned_project(db, owner_id, project_id)
    if episode_id is not None:
        from app.models import Episode

        episode = db.get(Episode, episode_id)
        if not episode or episode.project_id != project.id:
            raise ValidationError("集不存在或不属于该项目")
    board = FreeCanvasBoard(project_id=project.id, episode_id=episode_id, title=(title or "").strip() or "未命名画布", viewport=viewport)
    db.add(board)
    db.commit()
    db.refresh(board)
    return board


def _load_board(db: Session, owner_id: int, board_id: int) -> FreeCanvasBoard:
    board = (
        db.query(FreeCanvasBoard)
        .options(
            selectinload(FreeCanvasBoard.nodes).selectinload(FreeCanvasNode.labels),
            selectinload(FreeCanvasBoard.edges),
        )
        .filter(FreeCanvasBoard.id == board_id)
        .first()
    )
    if not board:
        raise BoardNotFoundError("画布不存在")
    _owned_project(db, owner_id, board.project_id)
    return board


def get_board(db: Session, owner_id: int, board_id: int) -> FreeCanvasBoard:
    return _load_board(db, owner_id, board_id)


def patch_board(
    db: Session,
    owner_id: int,
    board_id: int,
    *,
    lock_version: int | None,
    title: str | None = None,
    viewport: dict | None = None,
) -> FreeCanvasBoard:
    board = _load_board(db, owner_id, board_id)
    if lock_version is not None and lock_version != board.lock_version:
        raise BoardConflictError("画布已被其他操作修改，请刷新后重试")
    if title is not None:
        board.title = title.strip() or board.title
    if viewport is not None:
        board.viewport = viewport
    board.lock_version = (board.lock_version or 0) + 1
    db.commit()
    db.refresh(board)
    return board


def delete_board(db: Session, owner_id: int, board_id: int) -> None:
    board = _load_board(db, owner_id, board_id)
    db.delete(board)
    db.commit()


# ---- labels ----

def list_labels(db: Session, owner_id: int, project_id: int) -> list[dict[str, Any]]:
    _owned_project(db, owner_id, project_id)
    rows = db.scalars(select(FreeCanvasLabel).where(FreeCanvasLabel.project_id == project_id).order_by(FreeCanvasLabel.id)).all()
    return [label_out(row) for row in rows]


def create_label(db: Session, owner_id: int, project_id: int, *, name: str, color: str | None) -> FreeCanvasLabel:
    _owned_project(db, owner_id, project_id)
    clean = (name or "").strip()
    if not clean:
        raise ValidationError("标签名不能为空")
    exists = db.scalars(
        select(FreeCanvasLabel).where(FreeCanvasLabel.project_id == project_id, FreeCanvasLabel.name == clean)
    ).first()
    if exists:
        raise LabelConflictError("同名标签已存在")
    label = FreeCanvasLabel(project_id=project_id, name=clean, color=color or "#a7d8d1")
    db.add(label)
    db.commit()
    db.refresh(label)
    return label


def delete_label(db: Session, owner_id: int, project_id: int, label_id: int) -> None:
    _owned_project(db, owner_id, project_id)
    label = db.get(FreeCanvasLabel, label_id)
    if not label or label.project_id != project_id:
        raise BoardNotFoundError("标签不存在")
    db.query(FreeCanvasNodeLabel).filter(FreeCanvasNodeLabel.label_id == label_id).delete()
    db.delete(label)
    db.commit()


# ---- nodes / edges 批量保存 ----

def _validate_kind(kind: str) -> None:
    if kind not in ("content", "generator", "note"):
        raise ValidationError(f"未知节点类型：{kind}")


def apply_delta(
    db: Session,
    owner_id: int,
    board_id: int,
    *,
    lock_version: int | None,
    upsert_nodes: list[dict[str, Any]],
    remove_node_ids: list[int],
    upsert_edges: list[dict[str, Any]],
    remove_edge_ids: list[int],
) -> FreeCanvasBoard:
    """一次请求内完成节点/连线的增改删；失败整批回滚。"""
    board = _load_board(db, owner_id, board_id)
    if lock_version is not None and lock_version != board.lock_version:
        raise BoardConflictError("画布已被其他操作修改，请刷新后重试")

    existing_nodes = {node.id: node for node in board.nodes}
    label_ids = set(db.scalars(select(FreeCanvasLabel.id).where(FreeCanvasLabel.project_id == board.project_id)).all())

    touched_nodes: list[int] = []
    try:
        for item in upsert_nodes:
            _validate_kind(str(item.get("kind") or ""))
            node_id = item.get("id")
            if node_id and int(node_id) in existing_nodes:
                node = existing_nodes[int(node_id)]
            else:
                node = FreeCanvasNode(board_id=board.id, kind=str(item["kind"]))
                db.add(node)
                existing_nodes[node.id if node.id else -(len(existing_nodes) + 1)] = node
                db.flush()
                existing_nodes[node.id] = node
            node.kind = str(item["kind"])
            node.pos_x = float(item.get("pos_x") or 0.0)
            node.pos_y = float(item.get("pos_y") or 0.0)
            node.width = item.get("width")
            node.height = item.get("height")
            node.payload = item.get("payload") or {}
            requested_labels: list[int] = list(item.get("label_ids") or [])
            unknown = [lid for lid in requested_labels if lid not in label_ids]
            if unknown:
                raise ValidationError(f"标签不存在：{unknown}")
            node.labels = db.query(FreeCanvasLabel).filter(FreeCanvasLabel.id.in_(requested_labels)).all() if requested_labels else []
            touched_nodes.append(node.id)

        for node_id in remove_node_ids:
            node = existing_nodes.get(int(node_id))
            if not node:
                continue
            db.delete(node)
            existing_nodes.pop(int(node_id), None)
        db.flush()

        valid_node_ids = set(existing_nodes)
        existing_edges = {edge.id: edge for edge in board.edges}
        kept_edges: list[FreeCanvasEdge] = []
        for item in upsert_edges:
            from_id, to_id = int(item.get("from_node_id") or 0), int(item.get("to_node_id") or 0)
            if from_id not in valid_node_ids or to_id not in valid_node_ids:
                raise ValidationError(f"连线端点不存在：{from_id}→{to_id}")
            edge_id = item.get("id")
            if edge_id and int(edge_id) in existing_edges:
                edge = existing_edges[int(edge_id)]
            else:
                edge = FreeCanvasEdge(board_id=board.id, from_node_id=from_id, to_node_id=to_id)
                db.add(edge)
                db.flush()
                existing_edges[edge.id] = edge
            edge.from_node_id = from_id
            edge.from_port = str(item.get("from_port") or "out")
            edge.to_node_id = to_id
            edge.to_port = str(item.get("to_port") or "in")
            kept_edges.append(edge)
        for edge_id in remove_edge_ids:
            edge = existing_edges.get(int(edge_id))
            if edge:
                db.delete(edge)
                existing_edges.pop(int(edge_id), None)
        db.flush()
        board.lock_version = (board.lock_version or 0) + 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    return _load_board(db, owner_id, board_id)
