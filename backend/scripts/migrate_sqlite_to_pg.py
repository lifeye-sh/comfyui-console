"""SQLite → PostgreSQL 一次性数据迁移（comfyui-console）。

用法（backend 目录）：
    python scripts/migrate_sqlite_to_pg.py \
        --sqlite data/app.db \
        --pg postgresql+psycopg://comfy:comfy@localhost:5433/comfyui_console

要点：
- 目标库必须是已经 alembic upgrade head 的空库（仅 alembic_version 已写入）。
- 按 FK 拓扑顺序复制（parents first），逐表 INSERT，保留主键值。
- SERIAL 序列用 setval(max(id)) 校正。
- free_canvas_node_labels / gallery_references 是复合主键，无序列。
- settings 主键为 key(varchar)，无序列。
- JSON 列在 sqlite 中以 TEXT 存 JSON 字符串，直接传值（psycopg 会存入 jsonb）。
- BOOLEAN 列 sqlite 为 0/1，直接传值。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from sqlalchemy import create_engine, text

# 复制顺序：拓扑序（手工确认过），父表在前。
TABLE_ORDER = [
    "users", "resources", "short_drama_projects", "source_documents",
    "workflows", "generation_types", "nodes", "settings",
    "prompt_categories", "prompts", "resource_folders", "image_provider_configs",
    "ai_provider_configs", "ai_prompt_templates",
    "story_versions", "adaptation_candidates", "creative_jobs",
    "assistant_conversations", "assistant_plan_runs", "assistant_plan_steps",
    "assistant_messages", "assistant_actions", "assistant_usage",
    "audit_logs", "workflow_versions", "batches",
    "drama_characters", "character_relationships", "character_variants",
    "drama_episodes", "drama_locations", "drama_props",
    "drama_structured_imports", "drama_scenes", "drama_shots",
    "tasks", "drama_takes", "shot_character_bindings", "shot_task_links",
    "free_canvas_boards", "free_canvas_labels", "free_canvas_nodes",
    "free_canvas_edges", "free_canvas_node_labels",
    "gallery_references", "generation_type_config_versions",
    "project_briefs", "project_resource_links", "project_asset_versions",
    "screenplay_revision_candidates", "script_manifest_versions",
    "shares", "source_chapters", "source_paragraphs",
    "storyboard_candidates", "task_events", "task_resources",
    "novel_analysis_versions",
    "v3_director_conversations", "v3_context_snapshots",
    "v3_director_workflow_runs", "v3_director_step_states",
    "v3_director_messages", "v3_action_proposals", "v3_approval_decisions",
    "v3_artifact_dependencies", "v3_palette_versions", "v3_style_bible_versions",
    "v3_generation_manifests", "v3_manifest_items", "v3_manifest_references",
    "v3_audit_runs", "v3_audit_issues", "v3_audit_issue_targets",
    "v3_character_anchor_versions", "v3_character_state_versions",
    "v3_continuity_facts", "v3_detected_gaps",
    "v3_script_ledger_versions", "v3_ledger_decisions", "v3_ledger_scenes",
    "v3_spatial_plan_versions", "v3_location_view_versions",
    "v3_manifest_item_task_links", "v3_prop_anchor_versions",
    "v3_scene_character_appearances", "v3_scene_prop_states",
    "v3_stable_identities", "v3_stale_records", "v3_story_beats",
    "world_candidates", "character_relationships",
]

# 复合主键/无自增主键的表：不需要 setval。
NO_SERIAL = {"free_canvas_node_labels", "gallery_references", "settings"}


def resolve_order(conn: sqlite3.Connection) -> list[str]:
    """按 sqlite 实际存在的表交集 + FK 依赖做拓扑排序。"""
    tabs = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'alembic_%'")}
    edges: dict[str, set[str]] = {}
    for t in tabs:
        deps = set()
        for fk in conn.execute(f"PRAGMA foreign_key_list('{t}')"):
            parent = fk[2]
            if parent in tabs and parent != t:
                deps.add(parent)
        edges[t] = deps
    order: list[str] = []
    seen: set[str] = set()

    def visit(t: str, stack: set[str]) -> None:
        if t in seen or t in stack:
            return
        stack.add(t)
        for p in sorted(edges[t]):
            visit(p, stack)
        stack.discard(t)
        seen.add(t)
        order.append(t)

    for t in sorted(tabs):
        visit(t, set())
    # sqlite 未声明、但 PG 有 FK 的隐含依赖（0005 起 resources.folder_id）：
    # 保证 resource_folders 先于 resources。
    if "resources" in order and "resource_folders" in order:
        if order.index("resources") < order.index("resource_folders"):
            order.remove("resource_folders")
            order.insert(order.index("resources"), "resource_folders")
    return order


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", required=True)
    ap.add_argument("--pg", required=True)
    ap.add_argument("--truncate-first", action="store_true",
                    help="先清空 PG 目标表（按逆拓扑序 TRUNCATE CASCADE）")
    args = ap.parse_args()

    sconn = sqlite3.connect(f"file:{args.sqlite}?mode=ro", uri=True)
    sconn.row_factory = sqlite3.Row

    # 先取 PG 端每张表的列类型，用于把 sqlite 的 int 0/1 转成 bool（PG 严格区分 smallint/boolean）。
    pg = create_engine(args.pg)
    with pg.connect() as pmeta:
        pg_bool_cols: dict[str, set[str]] = {}
        pg_json_cols: dict[str, set[str]] = {}
        for tname, cname in pmeta.execute(text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND data_type='boolean'")):
            pg_bool_cols.setdefault(tname, set()).add(cname)
        for tname, cname in pmeta.execute(text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND data_type IN ('json','jsonb')")):
            pg_json_cols.setdefault(tname, set()).add(cname)

    order = resolve_order(sconn)
    # 环形 FK 对（sqlite 声明了双向 FK）：
    # ① generation_types.default_workflow_id ↔ workflows.generation_type_id
    # ② v3_palette_versions.style_bible_id ↔ v3_style_bible_versions.palette_version_id
    # 两阶段处理：先插（FK 列置 NULL），所有表拷完后 UPDATE 回填。
    if "generation_types" in order and "workflows" in order:
        order.remove("generation_types")
        order.insert(0, "generation_types")
    print(f"[plan] {len(order)} tables to copy")

    # 两阶段回填清单：{table: {fk_col: (pk_col_of_this_table, target_table_id_col)}}
    CIRCULAR = {
        "generation_types": {
            "default_workflow_id": ("id", "workflows"),
        },
        "v3_palette_versions": {
            "style_bible_id": ("id", "v3_style_bible_versions"),
        },
        "v3_style_bible_versions": {
            "palette_version_id": ("id", "v3_palette_versions"),
        },
    }

    # sqlite 未声明/晚加的 FK：源数据中存在孤儿引用，PG 会拒绝。
    # 列可空 → 迁移时置 NULL（画面引用丢失是既定事实，不阻塞迁移）。
    # 列非空 → 跳过这些行（shot_task_links.task_id 指向已删任务）。
    NULLABLE_ORPHANS = {
        "drama_shots": ["first_frame_resource_id", "last_frame_resource_id"],
    }
    SKIP_ROWS_FILTER = {
        # (table, filter_sql)
        "shot_task_links": "task_id NOT IN (SELECT id FROM tasks)",
    }

    with pg.begin() as pgc:
        if args.truncate_first:
            for t in reversed(order):
                pgc.execute(text(f'TRUNCATE TABLE "{t}" CASCADE'))
            print("[plan] truncated all target tables")

        total = 0
        for t in order:
            skiplist = SKIP_ROWS_FILTER.get(t)
            if skiplist:
                skipped = sconn.execute(f'SELECT COUNT(*) FROM "{t}" WHERE {skiplist}').fetchone()[0]
                rows = sconn.execute(f'SELECT * FROM "{t}" WHERE NOT ({skiplist})').fetchall()
                if skipped:
                    print(f"[skip] {t}: {skipped} orphan rows excluded")
            else:
                rows = sconn.execute(f'SELECT * FROM "{t}"').fetchall()
            if not rows:
                print(f"[copy] {t}: 0 rows")
                continue
            # 表内自引用 FK（如 resource_folders.parent_id）：先父后子重排。
            if t == "resource_folders":
                byid = {r["id"]: r for r in rows}
                ordered: list = []
                seen_ids: set[int] = set()

                def visit(i: int) -> None:
                    if i in seen_ids:
                        return
                    seen_ids.add(i)
                    p = byid[i]["parent_id"]
                    if p is not None and p in byid and p not in seen_ids:
                        visit(p)
                    ordered.append(byid[i])

                for i in sorted(byid):
                    visit(i)
                rows = ordered
            cols = list(rows[0].keys())
            bool_cols = pg_bool_cols.get(t, set()) & set(cols)
            json_cols = pg_json_cols.get(t, set()) & set(cols)
            circular_cols = set(CIRCULAR.get(t, {}).keys())
            null_cols = set(NULLABLE_ORPHANS.get(t, []))
            collist = ", ".join(f'"{c}"' for c in cols)
            # 每行转 dict；Row→tuple 再 zip，保证顺序
            payload = []
            for r in rows:
                d = {}
                for i, c in enumerate(cols):
                    v = r[c]
                    if c in bool_cols and v is not None:
                        v = bool(v)
                    elif c in json_cols and isinstance(v, (int, float, str)) and v is not None:
                        # sqlite 里 JSON 列可能塞了裸标量（如 video_length_default=81）→ 包一层
                        v = json.dumps(v)
                    if c in circular_cols:
                        v = None  # 第一阶段置 NULL，稍后回填
                    elif c in null_cols and v is not None:
                        v = None  # 孤儿资源引用（源记录已被清理）置 NULL
                    d[f"p{i}"] = v
                payload.append(d)
            params = ", ".join(f":p{i}" for i in range(len(cols)))
            sql = text(f'INSERT INTO "{t}" ({collist}) VALUES ({params})')
            chunk = 500
            done = 0
            for i in range(0, len(payload), chunk):
                pgc.execute(sql, payload[i:i + chunk])
                done += len(payload[i:i + chunk])
            total += done
            print(f"[copy] {t}: {done} rows")

        # 回填环形 FK（第二阶段）
        for t, fks in CIRCULAR.items():
            for fk_col, (pk_col, _target) in fks.items():
                rows = sconn.execute(
                    f'SELECT "{pk_col}" AS pk, "{fk_col}" AS fk FROM "{t}" '
                    f'WHERE "{fk_col}" IS NOT NULL').fetchall()
                if not rows:
                    continue
                payloads = [{"pk": r["pk"], "fk": r["fk"]} for r in rows]
                pgc.execute(
                    text(f'UPDATE "{t}" SET "{fk_col}" = :fk WHERE "{pk_col}" = :pk'),
                    payloads)
                print(f"[backfill] {t}.{fk_col}: {len(rows)} rows")

        # 校正 SERIAL 序列
        for t in order:
            if t in NO_SERIAL:
                continue
            row = sconn.execute(
                f"SELECT MAX(rowid) FROM (SELECT rowid FROM \"{t}\")").fetchone() if False else None
            maxid = sconn.execute(f'SELECT MAX(id) FROM "{t}"').fetchone()[0]
            if maxid is not None:
                pgc.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), {int(maxid)}, true)"))
                print(f"[seq]  {t}: setval {maxid}")

    # 校验
    print("[verify] comparing row counts…")
    mismatch = 0
    with pg.connect() as pcheck:
        for t in order:
            src = sconn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            dst = pcheck.execute(text(f'SELECT COUNT(*) FROM "{t}"')).scalar() or 0
            flag = "OK " if src == dst else "*** MISMATCH ***"
            if src != dst:
                mismatch += 1
                print(f"[verify] {flag} {t}: sqlite={src} pg={dst}")
    print(f"[done] total={total} mismatch={mismatch}")
    return 1 if mismatch else 0


if __name__ == "__main__":
    sys.exit(main())
