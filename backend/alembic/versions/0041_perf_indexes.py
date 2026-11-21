"""性能索引：resources 按 owner + 软删过滤，resource_folders 按 owner + system_key 组合查询，
tasks.created_at 日期过滤（任务页时间筛选此前全表扫 17s，建索引后 0.03s）。

背景：素材/目录相关请求（列表、归档、系统目录查找）在绑定挂载盘上全表扫代价高昂；
owner_id 与 deleted_at、owner_id 与 system_key 的组合查询此前无索引支撑。

Revision ID: 0041_perf_indexes
Revises: 0040_free_canvas_boards
Create Date: 2026-11-20
"""
from __future__ import annotations

from alembic import op

revision = "0041_perf_indexes"
down_revision = "0040_free_canvas_boards"
branch_labels = None
depends_on = None

_TABLE = "resources"
_FOLDER_TABLE = "resource_folders"


def upgrade() -> None:
    op.create_index(
        "ix_resources_owner_deleted",
        _TABLE,
        ["owner_id", "deleted_at"],
    )
    op.create_index(
        "ix_resource_folders_owner_system",
        _FOLDER_TABLE,
        ["owner_id", "system_key"],
    )
    op.create_index(
        "ix_tasks_created_at",
        "tasks",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_tasks_created_at", table_name="tasks")
    op.drop_index("ix_resource_folders_owner_system", table_name=_FOLDER_TABLE)
    op.drop_index("ix_resources_owner_deleted", table_name=_TABLE)
