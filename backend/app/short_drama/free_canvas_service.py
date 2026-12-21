"""V5 自由画布服务层：boards / nodes / edges / labels CRUD 与批量保存（RFC §13.2）。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, selectinload

from app.models import (
    FreeCanvasBoard,
    FreeCanvasEdge,
    FreeCanvasLabel,
    FreeCanvasNode,
    FreeCanvasNodeLabel,
    ShortDramaProject,
    WorkflowVersion,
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
    """画布承载项目（m05057）：自由画布已从短剧项目内迁出为独立功能，项目仅作归属/分组——
    校验放宽为「项目存在且未删除」；不要求 project.owner_id == 当前用户。
    既有用户的画布（绑在 drama-* 用户名下的项目）在新入口下仍可访问。"""
    from app.short_drama.project_service import ProjectNotFoundError

    project = (
        db.query(ShortDramaProject)
        .filter(ShortDramaProject.id == project_id, ShortDramaProject.deleted_at.is_(None))
        .first()
    )
    if not project:
        raise ProjectNotFoundError("短剧项目不存在")
    return project


# ---- 序列化 ----

def board_out(board: FreeCanvasBoard) -> dict[str, Any]:
    nodes = [node_out(n) for n in board.nodes]
    # Older API-created generators may only specify a version. The editor needs its
    # parent workflow ID to fetch that version's schema, including historic versions.
    legacy = []
    for node in nodes:
        payload = node["payload"]
        if node["kind"] == "generator" and not payload.get("workflow_id"):
            try:
                version_id = int(payload.get("workflow_version_id"))
            except (ValueError, TypeError, OverflowError):
                continue
            if 0 < version_id <= 2**63 - 1:
                legacy.append((node, version_id))
    db = Session.object_session(board)
    if legacy and db is not None:
        version_ids = {version_id for _, version_id in legacy}
        parents = dict(db.execute(select(WorkflowVersion.id, WorkflowVersion.workflow_id)
                                  .where(WorkflowVersion.id.in_(version_ids))).all())
        for node, version_id in legacy:
            if version_id in parents:
                node["payload"] = {**node["payload"], "workflow_id": parents[version_id]}
    return {
        "id": board.id,
        "project_id": board.project_id,
        "episode_id": board.episode_id,
        "title": board.title,
        "viewport": board.viewport or {"x": 0, "y": 0, "zoom": 1},
        "lock_version": board.lock_version,
        "nodes": nodes,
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


def ensure_project(db: Session, owner_id: int) -> ShortDramaProject:
    """独立画布入口首载（m05057）：返回当前用户已有的"个人画布"项目，没有则自动创建。
    该项目只是画布的归属容器（不再被短剧项目列表刻意强调）。"""
    from app.short_drama import project_service
    from app.schemas.short_drama import ProjectCreateIn

    marker = "个人画布"
    rows, _total = project_service.list_projects(db, owner_id, page_size=100)
    for proj in rows:
        if ((proj.get("name") or "") or "").strip() == marker:
            return db.get(ShortDramaProject, proj["id"])
    return project_service.create_project(
        db, owner_id, ProjectCreateIn(name=marker, synopsis="自由画布的默认归属项目（画布独立入口自动创建）")
    )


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


def lock_board_for_write(db: Session, board_id: int) -> None:
    """Serialize edits and task results on both SQLite and PostgreSQL."""
    db.execute(
        update(FreeCanvasBoard)
        .where(FreeCanvasBoard.id == board_id)
        .values(lock_version=FreeCanvasBoard.lock_version, updated_at=FreeCanvasBoard.updated_at)
        .execution_options(synchronize_session=False)
    )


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
    lock_board_for_write(db, board_id)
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


def update_viewport(db: Session, owner_id: int, board_id: int, viewport: dict[str, Any]) -> dict[str, Any]:
    """轻量保存画布视口：仅更新 viewport 单列，不重载全量节点/边、不抬升 lock_version。"""
    row = (
        db.query(FreeCanvasBoard.id, FreeCanvasBoard.project_id, FreeCanvasBoard.lock_version)
        .filter(FreeCanvasBoard.id == board_id)
        .first()
    )
    if not row:
        raise BoardNotFoundError("画布不存在")
    _owned_project(db, owner_id, row.project_id)
    db.execute(
        update(FreeCanvasBoard)
        .where(FreeCanvasBoard.id == board_id)
        .values(viewport=viewport)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return {"id": row.id, "viewport": viewport, "lock_version": row.lock_version}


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


def _archived_nodes_for_delta(db: Session, board_id: int, items: list[dict[str, Any]]) -> list[FreeCanvasNode]:
    ids = [item["id"] for item in items if item.get("restore") and (item.get("id") or 0) > 0]
    clients = [key for item in items if (item.get("id") or 0) < 0
               and isinstance(key := (item.get("payload") or {}).get("canvas_client_id"), str)]
    if not ids and not clients:
        return []
    return list(db.scalars(select(FreeCanvasNode).where(
        FreeCanvasNode.board_id == board_id, FreeCanvasNode.deleted_at.is_not(None),
        or_(FreeCanvasNode.id.in_(ids), FreeCanvasNode.payload["canvas_client_id"].as_string().in_(clients)),
    )))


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
    lock_board_for_write(db, board_id)
    board = _load_board(db, owner_id, board_id)
    if lock_version is not None and lock_version != board.lock_version:
        raise BoardConflictError("画布已被其他操作修改，请刷新后重试")

    existing_nodes = {node.id: node for node in board.nodes}
    archived = _archived_nodes_for_delta(db, board_id, upsert_nodes)
    archived_by_id = {node.id: node for node in archived}
    nodes_by_client_id = {
        key: node for node in [*archived, *board.nodes]
        if isinstance(key := (node.payload or {}).get("canvas_client_id"), str)
    }
    # Negative IDs name new nodes within this delta (including their edge endpoints).
    temporary_ids: dict[int, int] = {}
    project_labels = {
        row.id: row
        for row in db.scalars(select(FreeCanvasLabel).where(FreeCanvasLabel.project_id == board.project_id)).all()
    }
    label_ids = set(project_labels)
    removed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    deferred: set[int] = set()

    try:
        for item in upsert_nodes:
            _validate_kind(str(item.get("kind") or ""))
            node_id = item.get("id")
            payload = item.get("payload") or {}
            client_id = payload.get("canvas_client_id")
            node = existing_nodes.get(node_id)
            restore = item.get("restore", False)
            if node is None and restore:
                node = archived_by_id.get(node_id)
            if node_id and node_id > 0 and node is None:
                raise BoardConflictError("节点已不存在，请重新加载画布")
            if node_id and node_id < 0:
                if not isinstance(client_id, str) or not client_id:
                    raise ValidationError("临时节点缺少客户端标识")
                node = nodes_by_client_id.get(client_id)
            if node is not None and node.deleted_at is not None and not restore:
                raise BoardConflictError("节点已删除，请重新加载画布")
            if node is not None and restore:
                if node.kind != item["kind"]:
                    raise ValidationError("恢复节点时类型不一致")
                # Run status can advance after deletion, and old boards may have no client key.
                payload = dict(payload)
                for key in ("run", "run_task_id", "canvas_client_id"):
                    if key in node.payload:
                        payload[key] = node.payload[key]
                    else:
                        payload.pop(key, None)
                node.deleted_at = None
                existing_nodes[node.id] = node
                deferred.update(node.deferred_output_task_ids or [])
                node.deferred_output_task_ids = None
            if node is None:
                node = FreeCanvasNode(board_id=board.id, kind=str(item["kind"]))
                db.add(node)
                db.flush()
                existing_nodes[node.id] = node
            if node_id and node_id < 0:
                temporary_ids[node_id] = node.id
                nodes_by_client_id[client_id] = node
            node.kind = str(item["kind"])
            node.pos_x = float(item.get("pos_x") or 0.0)
            node.pos_y = float(item.get("pos_y") or 0.0)
            node.width = item.get("width")
            node.height = item.get("height")
            node.payload = payload
            requested_labels: list[int] = list(item.get("label_ids") or [])
            unknown = [lid for lid in requested_labels if lid not in label_ids]
            if unknown and not restore:
                raise ValidationError(f"标签不存在：{unknown}")
            if unknown:
                requested_labels = [lid for lid in requested_labels if lid in label_ids]
            node.labels = [project_labels[lid] for lid in dict.fromkeys(requested_labels) if lid in project_labels] if requested_labels else []

        for node_id in remove_node_ids:
            node_id = temporary_ids.get(node_id, node_id)
            node = existing_nodes.get(int(node_id))
            if not node:
                continue
            node.deleted_at = removed_at
            existing_nodes.pop(int(node_id), None)
        db.flush()

        valid_node_ids = set(existing_nodes)
        existing_edges = {edge.id: edge for edge in board.edges}
        removed_edge_ids = set(remove_edge_ids)
        for edge in existing_edges.values():
            if edge.from_node_id not in valid_node_ids or edge.to_node_id not in valid_node_ids:
                removed_edge_ids.add(edge.id)
        edges_by_ports = {
            (e.from_node_id, e.from_port, e.to_node_id, e.to_port): e
            for e in board.edges if e.id not in removed_edge_ids
        }
        if upsert_edges:
            sources = {temporary_ids.get(e["from_node_id"], e["from_node_id"]) for e in upsert_edges}
            for edge in db.scalars(select(FreeCanvasEdge).where(
                FreeCanvasEdge.board_id == board_id, FreeCanvasEdge.deleted_at.is_not(None),
                FreeCanvasEdge.from_node_id.in_(sources),
            ).order_by(FreeCanvasEdge.id.desc())):
                existing_edges[edge.id] = edge
                if edge.id not in removed_edge_ids:
                    edges_by_ports.setdefault((edge.from_node_id, edge.from_port, edge.to_node_id, edge.to_port), edge)
        for item in upsert_edges:
            from_id, to_id = int(item.get("from_node_id") or 0), int(item.get("to_node_id") or 0)
            from_id = temporary_ids.get(from_id, from_id)
            to_id = temporary_ids.get(to_id, to_id)
            if from_id not in valid_node_ids or to_id not in valid_node_ids:
                raise ValidationError(f"连线端点不存在：{from_id}→{to_id}")
            edge_id = item.get("id")
            ports = (from_id, str(item.get("from_port") or "out"), to_id, str(item.get("to_port") or "in"))
            edge = existing_edges.get(edge_id) if edge_id else edges_by_ports.get(ports)
            if edge is None:
                edge = FreeCanvasEdge(board_id=board.id, from_node_id=from_id, to_node_id=to_id)
                db.add(edge)
                db.flush()
                existing_edges[edge.id] = edge
            elif edge_id:
                old_ports = (edge.from_node_id, edge.from_port, edge.to_node_id, edge.to_port)
                if edges_by_ports.get(old_ports) is edge:
                    del edges_by_ports[old_ports]
            edge.from_node_id, edge.from_port, edge.to_node_id, edge.to_port = ports
            edge.deleted_at = None
            edges_by_ports[ports] = edge
        for edge_id in removed_edge_ids:
            edge = existing_edges.get(int(edge_id))
            if edge:
                edge.deleted_at = removed_at
        db.flush()
        board.lock_version = (board.lock_version or 0) + 1
        if deferred:
            from app.models import Task
            from app.short_drama.free_canvas_run import apply_completed_outputs

            db.flush()
            for task in db.scalars(select(Task).where(Task.id.in_(deferred)).order_by(Task.id)):
                apply_completed_outputs(db, task)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return _load_board(db, owner_id, board_id)
