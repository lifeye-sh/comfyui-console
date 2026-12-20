"""Admin-managed Tela Studio connections."""
from alembic import op
import sqlalchemy as sa

revision = "0045_tela_mcp"
down_revision = "0044_global_assets"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tela_connections",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("endpoint", sa.String(512), nullable=False, unique=True),
        sa.Column("token_encrypted", sa.Text, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
    )


def downgrade():
    op.drop_table("tela_connections")
