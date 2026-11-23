"""扫描 PG 级 FK 约束在 sqlite 源数据中的孤儿引用，并生成 NULL 化清单。"""
import sqlite3
import sys

from sqlalchemy import create_engine, text

SQLITE = "data/app.db"
PG = "postgresql+psycopg://comfy:comfy@localhost:5433/comfyui_console"

db = sqlite3.connect(SQLITE)
pg = create_engine(PG)
sql_tabs = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

plans = []
with pg.connect() as c:
    rows = c.execute(text("""
        SELECT tc.table_name, kcu.column_name, ccu.table_name AS parent, ccu.column_name AS parent_col
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name=kcu.constraint_name AND tc.table_schema=kcu.table_schema
        JOIN information_schema.constraint_column_usage ccu
          ON ccu.constraint_name=tc.constraint_name AND ccu.table_schema=ccu.table_schema
        WHERE tc.constraint_type='FOREIGN KEY' AND tc.table_schema='public'
    """)).fetchall()
    seen = set()
    for t, col, parent, pcol in rows:
        key = (t, col)
        if key in seen:
            continue
        seen.add(key)
        # 自引用或子表不在 sqlite 里则跳过
        if t not in sql_tabs or parent not in sql_tabs:
            continue
        n = db.execute(
            f'SELECT COUNT(*) FROM "{t}" c WHERE c."{col}" IS NOT NULL AND NOT EXISTS '
            f'(SELECT 1 FROM "{parent}" p WHERE p."{pcol}"=c."{col}")').fetchone()[0]
        if n:
            info = [ci for ci in db.execute(f"PRAGMA table_info('{t}')") if ci[1] == col][0]
            ddl_type = [ci[2].upper() for ci in db.execute(f"PRAGMA table_info('{t}')") if ci[1] == col][0]
            plans.append((t, col, parent, n, info[3] == 0, ddl_type))

print("PG-level orphans (table, col, parent, count, nullable, ddl):")
for p in plans:
    print(" ", p)
total_bad = sum(1 for p in plans if not p[4])
print("non-nullable orphan columns:", total_bad)
db.close()
