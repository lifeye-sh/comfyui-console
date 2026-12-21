"""性能复合索引补齐：覆盖素材库分页、任务队列/用户筛选、批次、画布、全局资产与补偿重试热查询。"""
from __future__ import annotations

from sqlalchemy import inspect
from alembic import op

revision = "0046_perf_composite_indexes"
down_revision = "0045_tela_mcp"
branch_labels = None
depends_on = None

# (index_name, table_name, columns)
_INDEXES: list[tuple[str, str, list[str]]] = [
    ("ix_resources_owner_deleted_folder_id", "resources", ["owner_id", "deleted_at", "folder_id", "id"]),
    ("ix_resources_owner_deleted_media_id", "resources", ["owner_id", "deleted_at", "media_type", "id"]),
    ("ix_tasks_user_id_id", "tasks", ["user_id", "id"]),
    ("ix_tasks_status_priority_id", "tasks", ["status", "priority", "id"]),
    ("ix_tasks_user_created_at", "tasks", ["user_id", "created_at"]),
    ("ix_batches_user_template_id", "batches", ["user_id", "is_template", "id"]),
    ("ix_workflow_versions_workflow_id", "workflow_versions", ["workflow_id"]),
    ("ix_task_resources_task_role", "task_resources", ["task_id", "role"]),
    ("ix_task_resources_resource_role", "task_resources", ["resource_id", "role"]),
    ("ix_task_events_task_type", "task_events", ["task_id", "type"]),
    ("ix_fc_nodes_board_deleted", "free_canvas_nodes", ["board_id", "deleted_at"]),
    ("ix_fc_edges_board_deleted", "free_canvas_edges", ["board_id", "deleted_at"]),
    ("ix_fc_renders_status", "free_canvas_timeline_renders", ["status"]),
    ("ix_global_assets_primary_resource_id", "global_assets", ["primary_resource_id"]),
    ("ix_global_asset_variants_primary_resource_id", "global_asset_variants", ["primary_resource_id"]),
    ("ix_global_asset_versions_resource_id", "global_asset_versions", ["resource_id"]),
    ("ix_shot_task_links_status_retry", "shot_task_links", ["status", "next_retry_at"]),
]


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    existing_tables = set(inspector.get_table_names())
    index_cache: dict[str, set[str]] = {}
    for index_name, table_name, columns in _INDEXES:
        if table_name not in existing_tables:
            continue
        if table_name not in index_cache:
            index_cache[table_name] = {idx["name"] for idx in inspector.get_indexes(table_name)}
        if index_name in index_cache[table_name]:
            continue
        op.create_index(index_name, table_name, columns)
        index_cache[table_name].add(index_name)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    existing_tables = set(inspector.get_table_names())
    index_cache: dict[str, set[str]] = {}
    for index_name, table_name, _ in reversed(_INDEXES):
        if table_name not in existing_tables:
            continue
        if table_name not in index_cache:
            index_cache[table_name] = {idx["name"] for idx in inspector.get_indexes(table_name)}
        if index_name in index_cache[table_name]:
            op.drop_index(index_name, table_name=table_name)
