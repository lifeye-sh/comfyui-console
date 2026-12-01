"""全站共享角色库与场景道具库模型（迁移 0044）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, JSON, String, Text, and_
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

GLOBAL_ASSET_KINDS = ("character", "scene", "prop")


class GlobalAsset(Base, TimestampMixin):
    """全站共享角色 / 场景 / 道具资产卡片。"""

    __tablename__ = "global_assets"
    __table_args__ = (
        CheckConstraint("kind IN ('character','scene','prop')", name="ck_global_assets_kind"),
        Index("ix_global_assets_kind_deleted", "kind", "deleted_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    prompt_snippet: Mapped[str] = mapped_column(Text, default="", nullable=False)
    negative_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    extra_meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    primary_resource_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("resources.id", ondelete="SET NULL"), nullable=True
    )
    reference_resource_ids: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    legacy_source: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)

    variants: Mapped[list["GlobalAssetVariant"]] = relationship(
        back_populates="asset",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="GlobalAssetVariant.sort_order, GlobalAssetVariant.id",
        primaryjoin=lambda: and_(
            GlobalAsset.id == GlobalAssetVariant.asset_id,
            GlobalAssetVariant.deleted_at.is_(None),
        ),
    )
    versions: Mapped[list["GlobalAssetVersion"]] = relationship(
        back_populates="asset",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="GlobalAssetVersion.version_no.desc(), GlobalAssetVersion.id.desc()",
    )


class GlobalAssetVariant(Base, TimestampMixin):
    """资产造型/状态变体（角色服装变体、场景昼夜天气、道具不同形态）。"""

    __tablename__ = "global_asset_variants"
    __table_args__ = (
        Index("ix_global_asset_variants_asset_deleted", "asset_id", "deleted_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("global_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_snippet: Mapped[str] = mapped_column(Text, default="", nullable=False)
    primary_resource_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("resources.id", ondelete="SET NULL"), nullable=True
    )
    reference_resource_ids: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)

    asset: Mapped["GlobalAsset"] = relationship(back_populates="variants")


class GlobalAssetVersion(Base, TimestampMixin):
    """资产历史版本快照（AI 生成候选、手动换图归档、画布捕获等）。"""

    __tablename__ = "global_asset_versions"
    __table_args__ = (
        Index("ix_global_asset_versions_asset_ver", "asset_id", "version_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("global_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    variant_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("global_asset_variants.id", ondelete="SET NULL"), nullable=True, index=True
    )
    version_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    resource_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("resources.id", ondelete="SET NULL"), nullable=True
    )
    source_task_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    purpose: Mapped[str] = mapped_column(String(32), default="manual_adopt", nullable=False)
    prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    generation_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    asset: Mapped["GlobalAsset"] = relationship(back_populates="versions")


__all__ = ["GLOBAL_ASSET_KINDS", "GlobalAsset", "GlobalAssetVariant", "GlobalAssetVersion"]
