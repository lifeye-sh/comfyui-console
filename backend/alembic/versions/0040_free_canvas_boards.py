"""Free-canvas tables (V5): boards, nodes, edges, labels + node-label link."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0040_free_canvas_boards"
down_revision = "0039_assistant_skeleton"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "free_canvas_boards",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("short_drama_projects.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("episode_id", sa.Integer(), sa.ForeignKey("drama_episodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("title", sa.String(128), nullable=False, server_default="未命名画布"),
        sa.Column("viewport", sa.JSON(), nullable=True),
        sa.Column("lock_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_free_canvas_boards_project", "free_canvas_boards", ["project_id", "updated_at"])

    op.create_table(
        "free_canvas_nodes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("board_id", sa.Integer(), sa.ForeignKey("free_canvas_boards.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("pos_x", sa.Float(), nullable=False, server_default="0"),
        sa.Column("pos_y", sa.Float(), nullable=False, server_default="0"),
        sa.Column("width", sa.Float(), nullable=True),
        sa.Column("height", sa.Float(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("position_z", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('content','generator','note')", name="ck_free_canvas_nodes_kind"),
    )
    op.create_index("ix_free_canvas_nodes_board_kind", "free_canvas_nodes", ["board_id", "kind"])

    op.create_table(
        "free_canvas_edges",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("board_id", sa.Integer(), sa.ForeignKey("free_canvas_boards.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("from_node_id", sa.Integer(), sa.ForeignKey("free_canvas_nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_port", sa.String(64), nullable=False, server_default="out"),
        sa.Column("to_node_id", sa.Integer(), sa.ForeignKey("free_canvas_nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("to_port", sa.String(64), nullable=False, server_default="in"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_free_canvas_edges_from", "free_canvas_edges", ["from_node_id", "from_port"])
    op.create_index("ix_free_canvas_edges_to", "free_canvas_edges", ["to_node_id", "to_port"])

    op.create_table(
        "free_canvas_labels",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("short_drama_projects.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("color", sa.String(16), nullable=False, server_default="#a7d8d1"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("uq_free_canvas_labels_project_name", "free_canvas_labels", ["project_id", "name"], unique=True)

    op.create_table(
        "free_canvas_node_labels",
        sa.Column("node_id", sa.Integer(), sa.ForeignKey("free_canvas_nodes.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("label_id", sa.Integer(), sa.ForeignKey("free_canvas_labels.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("free_canvas_node_labels")
    op.drop_table("free_canvas_labels")
    op.drop_table("free_canvas_edges")
    op.drop_table("free_canvas_nodes")
    op.drop_table("free_canvas_boards")
