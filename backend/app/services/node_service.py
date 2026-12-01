"""节点服务：CRUD、健康探测、能力采集。"""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session

from app.comfy.client import ComfyUIClient
from app.models import Node
from app.schemas.schemas import NodeCreateIn, NodePatchIn


def list_nodes(db: Session) -> list[Node]:
    return db.query(Node).order_by(Node.id).all()


def create_node(db: Session, body: NodeCreateIn) -> Node:
    node = Node(name=body.name, base_url=body.base_url, ws_url=body.ws_url, tags=body.tags, max_concurrent=body.max_concurrent)
    db.add(node)
    db.commit()
    db.refresh(node)
    return node


def patch_node(db: Session, node: Node, body: NodePatchIn) -> Node:
    for f in ("name", "base_url", "ws_url", "tags", "max_concurrent", "status"):
        v = getattr(body, f, None)
        if v is not None:
            setattr(node, f, v)
    db.commit()
    db.refresh(node)
    return node


def delete_node(db: Session, node: Node) -> None:
    db.delete(node)
    db.commit()


async def probe_node(node: Node) -> dict:
    """探测节点：系统状态 + 在线标记。失败抛异常。"""
    client = ComfyUIClient(node.id, node.base_url, node.ws_url)
    try:
        info = await client.probe()
        return info
    finally:
        await client.aclose()


def probe_error_message(error: Exception) -> str:
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return "连接或响应超时，请检查后端到 ComfyUI 节点的网络及服务状态"
    if isinstance(error, httpx.ConnectError):
        return "无法连接 ComfyUI 节点，请检查地址、端口及防火墙"
    return str(error).strip() or error.__class__.__name__


def mark_seen(db: Session, node: Node, status: str = "online") -> None:
    node.status = status
    now = datetime.now(timezone.utc)
    node.last_probe_at = now
    if status == "online":
        node.last_seen_at = now
        node.consecutive_failures = 0
        node.health_error = None
    db.commit()


def mark_probe_failed(db: Session, node: Node, error: str, offline_after: int = 3) -> None:
    node.last_probe_at = datetime.now(timezone.utc)
    node.consecutive_failures = (node.consecutive_failures or 0) + 1
    node.health_error = (error.strip() or "节点探测失败，未返回详细原因")[:500]
    node.status = "offline" if node.consecutive_failures >= offline_after else "degraded"
    db.commit()
