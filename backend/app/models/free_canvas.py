# V5 自由画布模型：看板 / 节点 / 连线 / 自由标签（RFC §13.2，迁移 0040）。
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, JSON, String, Text, and_
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

NODE_KINDS = ("content", "generator", "note")
CONTENT_SOURCES = ("uploads", "library", "run_output")


class FreeCanvasBoard(Base, TimestampMixin):
    """项目内命名画布：一集/一剧/任意用途皆可建；画布是自由模式下的第一事实源。"""

    __tablename__ = "free_canvas_boards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("short_drama_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    episode_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("drama_episodes.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(128), nullable=False, default="未命名画布")
    # 视口（缩放/平移），自由 JSON：{"x":..,"y":..,"zoom":..}
    viewport: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    nodes: Mapped[List["FreeCanvasNode"]] = relationship(
        back_populates="board", cascade="all, delete-orphan", passive_deletes=True,
        primaryjoin=lambda: and_(FreeCanvasBoard.id == FreeCanvasNode.board_id, FreeCanvasNode.deleted_at.is_(None)),
    )
    edges: Mapped[List["FreeCanvasEdge"]] = relationship(
        back_populates="board", cascade="all, delete-orphan", passive_deletes=True,
        primaryjoin=lambda: and_(FreeCanvasBoard.id == FreeCanvasEdge.board_id, FreeCanvasEdge.deleted_at.is_(None)),
    )


class FreeCanvasNode(Base, TimestampMixin):
    """画布节点：仅内容 / 生成 / 便签三种，payload 自由 JSON、无领域外键。"""

    __tablename__ = "free_canvas_nodes"
    __table_args__ = (
        CheckConstraint("kind IN ('content','generator','note')", name="ck_free_canvas_nodes_kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    board_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("free_canvas_boards.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # 画布上的布局坐标（前端渲染用，业务无关）
    pos_x: Mapped[float] = mapped_column(nullable=False, default=0.0)
    pos_y: Mapped[float] = mapped_column(nullable=False, default=0.0)
    width: Mapped[Optional[float]] = mapped_column(nullable=True)
    height: Mapped[Optional[float]] = mapped_column(nullable=True)
    # 三种 kind 共用的自由载荷：
    # content: {resource_id, source(uploads|library|run_output)}
    # generator: {generation_type_id?, workflow_version_id?, prompt, params{}}
    # note: {text}
    payload: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    position_z: Mapped[float] = mapped_column(nullable=False, default=0.0)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    deferred_output_task_ids: Mapped[Optional[List[int]]] = mapped_column(JSON, nullable=True)

    board: Mapped["FreeCanvasBoard"] = relationship(back_populates="nodes")
    labels: Mapped[List["FreeCanvasLabel"]] = relationship(
        secondary="free_canvas_node_labels", back_populates="nodes"
    )


class FreeCanvasEdge(Base, TimestampMixin):
    """用户自由连线：from→to 即数据流方向。"""

    __tablename__ = "free_canvas_edges"
    __table_args__ = (
        Index("ix_free_canvas_edges_from", "from_node_id", "from_port"),
        Index("ix_free_canvas_edges_to", "to_node_id", "to_port"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    board_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("free_canvas_boards.id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_node_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("free_canvas_nodes.id", ondelete="CASCADE"), nullable=False
    )
    from_port: Mapped[str] = mapped_column(String(64), nullable=False, default="out")
    to_node_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("free_canvas_nodes.id", ondelete="CASCADE"), nullable=False
    )
    to_port: Mapped[str] = mapped_column(String(64), nullable=False, default="in")
    deleted_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)

    board: Mapped["FreeCanvasBoard"] = relationship(back_populates="edges")


class FreeCanvasLabel(Base, TimestampMixin):
    """项目级自由标签：任意命名，仅组织用途，随建随删。"""

    __tablename__ = "free_canvas_labels"
    __table_args__ = (
        Index("uq_free_canvas_labels_project_name", "project_id", "name", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("short_drama_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    color: Mapped[str] = mapped_column(String(16), nullable=False, default="#a7d8d1")

    nodes: Mapped[List["FreeCanvasNode"]] = relationship(
        secondary="free_canvas_node_labels", back_populates="labels"
    )


class FreeCanvasTimeline(Base, TimestampMixin):
    """画布内剪辑工程（时间轴版本）：一张画布可有多个版本（粗剪/精剪/竖屏）。

    timeline_json 是非破坏性剪辑描述（主画面轨 / 音频轨 / 字幕轨），只引用 resource_id，
    与画布节点弱耦合（source_node_id 仅用于定位与替换提示）。
    """

    __tablename__ = "free_canvas_timelines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    board_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("free_canvas_boards.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(128), nullable=False, default="主时间轴")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    aspect_ratio: Mapped[str] = mapped_column(String(16), nullable=False, default="16:9")
    fps: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    resolution_preset: Mapped[str] = mapped_column(String(16), nullable=False, default="1080p")
    timeline_json: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)


class FreeCanvasTimelineRender(Base, TimestampMixin):
    """时间轴导出渲染任务：提交时快照 timeline_json，后台 FFmpeg 渲染，产物入素材库。"""

    __tablename__ = "free_canvas_timeline_renders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    timeline_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("free_canvas_timelines.id", ondelete="CASCADE"), nullable=False, index=True
    )
    board_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("free_canvas_boards.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    # queued | running | completed | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    export_options: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    snapshot_json: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    output_resource_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("resources.id", ondelete="SET NULL"), nullable=True
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)


class FreeCanvasNodeLabel(Base, TimestampMixin):
    """节点↔标签多对多关联表。"""

    __tablename__ = "free_canvas_node_labels"

    node_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("free_canvas_nodes.id", ondelete="CASCADE"), primary_key=True
    )
    label_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("free_canvas_labels.id", ondelete="CASCADE"), primary_key=True
    )
