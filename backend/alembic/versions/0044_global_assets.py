"""Global character/scene/prop asset library tables."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0044_global_assets"
down_revision = "0043_free_canvas_timelines"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "global_assets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False, index=True),
        sa.Column("name", sa.String(128), nullable=False, index=True),
        sa.Column("aliases", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("tags", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("prompt_snippet", sa.Text(), nullable=False, server_default=""),
        sa.Column("negative_prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("extra_meta", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("primary_resource_id", sa.Integer(), sa.ForeignKey("resources.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reference_resource_ids", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("legacy_source", sa.JSON(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True, index=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('character','scene','prop')", name="ck_global_assets_kind"),
    )
    op.create_index("ix_global_assets_kind_deleted", "global_assets", ["kind", "deleted_at"])

    op.create_table(
        "global_asset_variants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("asset_id", sa.Integer(), sa.ForeignKey("global_assets.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("prompt_snippet", sa.Text(), nullable=False, server_default=""),
        sa.Column("primary_resource_id", sa.Integer(), sa.ForeignKey("resources.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reference_resource_ids", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True, index=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_global_asset_variants_asset_deleted", "global_asset_variants", ["asset_id", "deleted_at"])

    op.create_table(
        "global_asset_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("asset_id", sa.Integer(), sa.ForeignKey("global_assets.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("variant_id", sa.Integer(), sa.ForeignKey("global_asset_variants.id", ondelete="SET NULL"), nullable=True, index=True),
        sa.Column("version_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("resource_id", sa.Integer(), sa.ForeignKey("resources.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("purpose", sa.String(32), nullable=False, server_default="manual_adopt"),
        sa.Column("prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("generation_snapshot", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_global_asset_versions_asset_ver", "global_asset_versions", ["asset_id", "version_no"])


def downgrade() -> None:
    op.drop_index("ix_global_asset_versions_asset_ver", table_name="global_asset_versions")
    op.drop_table("global_asset_versions")
    op.drop_index("ix_global_asset_variants_asset_deleted", table_name="global_asset_variants")
    op.drop_table("global_asset_variants")
    op.drop_index("ix_global_assets_kind_deleted", table_name="global_assets")
    op.drop_table("global_assets")
