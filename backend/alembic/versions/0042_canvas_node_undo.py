"""Keep canvas node identity and incident wires across deletion and undo."""
from alembic import op
import sqlalchemy as sa

revision = "0042_canvas_node_undo"
down_revision = "0041_perf_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("free_canvas_nodes", sa.Column("deleted_at", sa.DateTime(), nullable=True))
    op.add_column("free_canvas_nodes", sa.Column("deferred_output_task_ids", sa.JSON(), nullable=True))
    op.add_column("free_canvas_edges", sa.Column("deleted_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    # Older consumers cannot distinguish archived rows from visible graph elements.
    op.execute("DELETE FROM free_canvas_edges WHERE deleted_at IS NOT NULL")
    op.execute("DELETE FROM free_canvas_nodes WHERE deleted_at IS NOT NULL")
    op.drop_column("free_canvas_edges", "deleted_at")
    op.drop_column("free_canvas_nodes", "deferred_output_task_ids")
    op.drop_column("free_canvas_nodes", "deleted_at")
