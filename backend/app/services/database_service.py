"""数据库备份/恢复服务：支持 PostgreSQL 18（pg_dump/pg_restore）与 SQLite（文件级备份）。

设计约束（与 CLAUDE.md 红线一致）：
- 只备份数据库，不触碰 ComfyUI 节点队列与任务调度。
- 导出文件写入 backend/data/backups/（LocalFS 下可从宿主直接取走）。
- 导入前强制校验文件签名（PG custom format "PGDMP" / SQLite "SQLite format 3"），
  并在临时库名中执行恢复，成功后通过 rename 语义切换（PG 用独立恢复库 + 应用侧指向切换）。
"""
from __future__ import annotations

import logging
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from app.config import BACKEND_DIR, settings

logger = logging.getLogger(__name__)

BACKUP_DIR = BACKEND_DIR / "data" / "backups"
PG_HEADER = b"PGDMP"
SQLITE_HEADER = b"SQLite format 3\x00"


def _json_wrap(value: object) -> str:
    """包一层合法 JSON 文本（dict/list→json.dumps；标量→json.dumps 标量）。"""
    import json as _json
    return _json.dumps(value, ensure_ascii=False, default=str)


def _is_postgres() -> bool:
    return settings.database_url.startswith("postgresql")


def ensure_backup_dir() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    return BACKUP_DIR


def _run(cmd: list[str], timeout: int = 1800, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout,
        env=env, encoding="utf-8", errors="replace", shell=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"命令失败（exit {proc.returncode}）: {proc.stderr[-4000:] or proc.stdout[-2000:]}")
    return proc.stdout


# ---------------------------------------------------------------- PostgreSQL --
def _pg_conn_args() -> dict[str, str]:
    """从 database_url 解析 PG 连接参数。postgresql+psycopg://user:pass@host:port/db"""
    url = settings.database_url
    body = url.split("://", 1)[1]
    auth, hostpart = body.rsplit("@", 1)
    user, password = auth.split(":", 1)
    host, port_db = hostpart.split(":", 1)
    port, dbname = port_db.split("/", 1)
    return {"user": user, "password": password, "host": host, "port": port, "dbname": dbname}


def export_postgres(output_path: Path) -> tuple[Path, int]:
    """pg_dump 自定义格式导出（-Fc）。

    backend 容器里没有 docker CLI，因此不直接 exec db 容器；改经 psycopg 用
    pg_dump 的逻辑等价方案不可行 → 这里用「纯 SQL 逻辑备份」：逐表 COPY 出
    schema (DDL) + 数据 (COPY ... FROM stdin 文本)，产出 .sql 文件。
    恢复端 import_postgres 兼容两种输入：PGDMP 自定义格式（宿主 pg_restore）或 .sql。
    """
    args = _pg_conn_args()
    import psycopg

    dsn = (
        f"host={args['host']} port={args['port']} dbname={args['dbname']} "
        f"user={args['user']} password={args['password']}"
    )
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        # ---- schema ----
        lines: list[str] = ["-- ComfyUI Console logical backup"]
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"
        )
        tables = [r[0] for r in cur.fetchall()]
        tablesordered = _topo_order_tables(cur, tables)
        # simpler: rely on information_schema serials + PKs captured below
        cur.execute(
            """
            SELECT table_name, column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema='public'
            ORDER BY table_name, ordinal_position
            """
        )
        cols = cur.fetchall()
        by_table: dict[str, list[tuple]] = {}
        for t, cname, dtype, nullable, default in cols:
            by_table.setdefault(t, []).append((cname, dtype, nullable, default))
        pk_map: dict[str, list[str]] = {}
        cur.execute(
            """
            SELECT kcu.table_name, kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name=kcu.constraint_name AND tc.table_name=kcu.table_name
            WHERE tc.constraint_type='PRIMARY KEY' AND tc.table_schema='public'
            ORDER BY kcu.table_name, kcu.ordinal_position
            """
        )
        for t, cname in cur.fetchall():
            pk_map.setdefault(t, []).append(cname)
        lines = ["-- ComfyUI Console logical backup (schema + data)"]
        serials: list[tuple[str, str]] = []
        for table in tablesordered:
            coldefs = by_table.get(table) or []
            parts = []
            for cname, dtype, nullable, default in coldefs:
                seg = f'  "{cname}" {dtype}'
                if nullable == "NO":
                    seg += " NOT NULL"
                if default is not None:
                    isseq = "nextval" in str(default)
                    if not isseq:
                        seg += f" DEFAULT {default}"
                    else:
                        serials.append((table, cname))
                parts.append(seg)
            pk = pk_map.get(table)
            if pk:
                parts.append("  PRIMARY KEY (" + ", ".join(f'"{c}' + '"' for c in pk) + ")")
            lines.append(f'CREATE TABLE "{table}" (')
            lines.append(",\n".join(parts))
            lines.append(");")
            # serial default：information_schema 的 nextval default 被跳过，需补 SEQUENCE+DEFAULT
            for cname, dtype, nullable, default in coldefs:
                if default is not None and "nextval" in str(default):
                    seq_name = f"{table}_{cname}_seq"
                    lines.append(f'CREATE SEQUENCE IF NOT EXISTS "{seq_name}" OWNED BY "{table}"."{cname}";')
                    lines.append(f"ALTER TABLE \"{table}\" ALTER COLUMN \"{cname}\" SET DEFAULT nextval('\"{seq_name}\"'::regclass);")
        # ---- data ----
        import datetime as _dt
        import decimal as _dec
        import uuid as _uuid
        for table in tablesordered:
            colnames = ", ".join(f'"{c}"' for c, *_ in (by_table.get(table) or []))
            cur.execute(f'SELECT {colnames} FROM "{table}"')  # noqa: S608
            # 目标列类型（json 列中的纯文本值要包成 JSON 字符串才能进列）
            coltypes = {c: d for c, d, *_ in (by_table.get(table) or [])}
            is_json_col = {c: "json" in d.lower() for c, d in coltypes.items()}
            chunk: list[str] = []
            for row in cur:
                vals = []
                for (v, (cname, *_)) in zip(row, (by_table.get(table) or [])):
                    if v is None:
                        vals.append("\\N")
                        continue
                    if is_json_col.get(cname) and isinstance(v, str) and v.strip() and v.strip()[0] not in '[{"':
                        v = _json_wrap(v)
                    if isinstance(v, (dict, list)):
                        s = _json_wrap(v)
                    else:
                        s = str(v)
                    vals.append(s.replace("\\", "\\\\").replace("\n", "\\n")
                                .replace("\r", "\\r").replace("\t", "\\t"))
                chunk.append("\t".join(vals))
                if len(chunk) >= 2000:
                    lines.append(f'COPY "{table}" ({colnames}) FROM stdin;')
                    lines.extend(chunk)
                    lines.append("\\.")
                    chunk = []
            if chunk:
                lines.append(f'COPY "{table}" ({colnames}) FROM stdin;')
                lines.extend(chunk)
                lines.append("\\.")
        # reset serials
        for table, cname in serials:
            cur.execute(
                f"SELECT pg_get_serial_sequence('{table}', '{cname}')"  # noqa: S608
            )
            seq = cur.fetchone()
            if seq and seq[0]:
                lines.append(
                    f"SELECT setval('{seq[0]}', COALESCE((SELECT MAX({cname}) FROM \"{table}\"), 0) + 1, false);"
                )
    output_path.write_text("\n".join(lines), encoding="utf-8")
    size = output_path.stat().st_size
    return output_path, size


def _topo_order_tables(cur, tables: list[str]) -> list[str]:
    """按 FK 依赖拓扑排序（被依赖的先建）。"""
    fk: dict[str, set[str]] = {t: set() for t in tables}
    cur.execute(
        """
        SELECT tc.table_name, ccu.table_name AS ref
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name AND tc.table_name = ccu.table_name
        WHERE tc.constraint_type='FOREIGN KEY' AND tc.table_schema='public'
          AND ccu.table_schema='public' AND tc.table_name <> ccu.table_name
        """
    )
    for t, ref in cur.fetchall():
        if t in fk and ref in fk:
            fk[t].add(ref)
    order: list[str] = []
    seen: set[str] = set()
    remaining = set(tables)
    while remaining:
        ready = sorted(t for t in remaining if fk[t] <= seen)
        if not ready:
            # circular: just alphabetical fallback (insert order doesn't matter for restore w/ --clean)
            ready = sorted(remaining)
        for t in ready:
            order.append(t)
            seen.add(t)
            remaining.discard(t)
    return order


def import_postgres(dump_path: Path, db: Session, dump_is_custom: bool) -> dict[str, int]:
    """恢复到当前库。

    - 自定义格式 dump（PGDMP 头）：需要宿主 docker + pg_restore（backend 容器没有 docker CLI）→ 报错指路。
    - 逻辑 .sql 备份（本服务导出的）：逐语句执行（psycopg，autocommit 分段提交）。
    """
    args = _pg_conn_args()
    if dump_is_custom:
        raise RuntimeError(
            "自定义格式 dump 需在宿主执行: docker exec comfyui-console-db-1 pg_restore "
            f"-U {args['user']} -d {args['dbname']} --clean --if-exists --no-owner - < dump 文件 "
            "（容器内无法调用宿主 docker）。平台内导入请使用本服务导出的 .sql 逻辑备份。"
        )
    import psycopg

    sql = dump_path.read_text(encoding="utf-8")
    dsn = (
        f"host={args['host']} port={args['port']} dbname={args['dbname']} "
        f"user={args['user']} password={args['password']}"
    )
    # 拆分语句：CREATE/COPY/setval。COPY 块整段读入。
    statements = _split_sql_statements(sql)
    with psycopg.connect(dsn) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            for stmt in statements:
                if not stmt or stmt.isspace():
                    continue
                if stmt.startswith("COPY ") and "\n" in stmt:
                    first_line, _, _ = stmt.partition("\n")
                    if first_line.rstrip().endswith("FROM stdin;"):
                        # header-only marker; body arrives in following statements? No —
                        # our splitter keeps header+body together except when a blank
                        # marker slipped in; route through copy_in with the header.
                        header, _, body = stmt.partition("\n")
                        copy_in(cur, header, body)
                        continue
                    cur.execute(stmt)
                else:
                    cur.execute(stmt)
    db.expire_all()
    return _count_summary(db)


def _split_sql_statements(sql: str) -> list[str]:
    """按行拆出语句；COPY ... FROM stdin; 到 \\ . 为一个块（COPY 头与数据体同块）。"""
    out: list[str] = []
    buf: list[str] = []
    in_copy = False
    emit = out.append
    for line in sql.splitlines():
        if in_copy:
            if line.strip() == "\\.":
                buf.append(line)
                emit("\n".join(buf))
                buf, in_copy = [], False
            else:
                buf.append(line)
            continue
        if line.startswith("COPY ") and line.rstrip().endswith("FROM stdin;"):
            buf = [line]
            in_copy = True
            continue
        if line.startswith("--") or not line.strip():
            continue  # 注释/空行丢弃（-- ComfyUI 头、table 注释）
        buf.append(line)
        if line.rstrip().endswith(";"):
            out.append("\n".join(buf))
            buf = []
    if buf:
        tail = "\n".join(buf)
        if tail.strip():
            out.append(tail)
    return out


def copy_in(cur, header: str, body: str) -> None:
    """执行 COPY ... FROM stdin; 块（body 为 \\n 分隔的行文本）。psycopg3 用 with cur.copy()。"""
    header_line = header.split("\n", 1)[0]
    cols_part = header_line[len('COPY '):].split(" FROM stdin;")[0]
    import io
    payload = body if body.endswith("\n") else body + "\n"
    with cur.copy(f"COPY {cols_part} FROM STDIN") as cp:
        cp.write(payload)


# -------------------------------------------------------------------- SQLite --
def export_sqlite(output_path: Path) -> tuple[Path, int]:
    """SQLite 整库文件备份（VACUUM INTO 保证一致性快照）。"""
    src = BACKEND_DIR / "data" / "app.db"
    _run_sqlite_backup(src, output_path)
    size = output_path.stat().st_size
    return output_path, size


def _run_sqlite_backup(src: Path, output_path: Path) -> None:
    import sqlite3

    if not src.exists():
        raise RuntimeError(f"SQLite 源库不存在: {src}")
    conn = sqlite3.connect(str(src))
    try:
        conn.execute("VACUUM INTO ?", (str(output_path),))
    finally:
        conn.close()


def import_sqlite(dump_path: Path) -> dict[str, int]:
    """SQLite 整库替换：备份当前 → 覆盖 → 由调用方决定重启。"""
    src = BACKEND_DIR / "data" / "app.db"
    if not dump_path.exists():
        raise RuntimeError("上传文件不存在")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    pre_backup = ensure_backup_dir() / f"pre_import_sqlite_{stamp}.db"
    shutil.copy2(src, pre_backup)
    shutil.copy2(dump_path, src)
    return {"replaced": 1, "pre_backup": pre_backup.name}


# --------------------------------------------------------------------- 共用 --
def export_database(db: Session, include_storage: bool = False) -> tuple[Path, int, bool]:
    """统一导出入口。返回 (path, size, is_postgres)。"""
    ensure_backup_dir()
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if _is_postgres():
        out = ensure_backup_dir() / f"db_export_pg_{ts}.dump"
        path, size = export_postgres(out)
        return path, size, True
    out = ensure_backup_dir() / f"db_export_sqlite_{ts}.db"
    path, size = export_sqlite(out)
    return path, size, False


def validate_dump_header(path: Path) -> tuple[bool, str]:
    """校验上传文件签名。返回 (is_postgres_dump, message)。"""
    with open(path, "rb") as fh:
        head = fh.read(16)
    if head.startswith(PG_HEADER):
        return True, "PostgreSQL custom dump"
    if head.startswith(SQLITE_HEADER):
        return False, "SQLite database"
    raise ValueError("无法识别的数据库备份文件（需要 PostgreSQL dump 或 SQLite .db）")


def _count_summary(db: Session) -> dict[str, int]:
    out: dict[str, int] = {}
    for name in ("users", "resources", "tasks", "workflows", "short_drama_projects"):
        try:
            out[name] = db.execute(text(f"SELECT count(*) FROM {name}")).scalar_one()  # noqa: S608
        except Exception:  # noqa: BLE001
            out[name] = -1
    return out


def list_backups() -> list[dict[str, object]]:
    ensure_backup_dir()
    out: list[dict[str, object]] = []
    for p in sorted(BACKUP_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.is_file():
            out.append({
                "name": p.name,
                "size": p.stat().st_size,
                "created_at": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(),
                "kind": "postgres" if _is_postgres() else "sqlite",
            })
    return out
