"""数据库备份/恢复管理端点 /api/v1/database（AdminUser 守卫）。"""
from __future__ import annotations

import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse

from app.core.deps import AdminUser, DBSession
from app.services import database_service

router = APIRouter(prefix="/database", tags=["database"])


@router.get("/backups")
def list_backups(admin: AdminUser) -> list[dict]:
    """列出 data/backups 下的既有备份文件。"""
    return database_service.list_backups()


@router.post("/export")
def export_database(admin: AdminUser, db: DBSession) -> FileResponse:
    """导出当前数据库（PG 自定义 dump / SQLite 快照文件）。"""
    try:
        path, size, is_pg = database_service.export_database(db)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"导出失败: {exc}") from exc
    media = "application/octet-stream"
    return FileResponse(
        path=path, media_type=media, filename=path.name,
        headers={
            "Content-Length": str(size),
            "X-Backup-Kind": "postgres" if is_pg else "sqlite",
            "Access-Control-Expose-Headers": "Content-Disposition, X-Backup-Filename, X-Backup-Kind",
            "X-Backup-Filename": path.name,
        },
    )


@router.post("/import")
def import_database(
    admin: AdminUser,
    db: DBSession,
    file: UploadFile = File(...),
) -> dict:
    """导入备份文件替换当前数据库（危险操作：覆盖现有数据）。

    - PostgreSQL dump → pg_restore --clean --if-exists 恢复到当前库。
    - SQLite .db → 备份现库后整文件替换（需重启后端生效）。
    """
    suffix = Path(file.filename or "backup.bin").suffix or ".bin"
    tmp = Path(tempfile.gettempdir()) / f"db_import_upload_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}{suffix}"
    try:
        with tmp.open("wb") as fh:
            shutil.copyfileobj(file.file, fh)
        is_pg, kind = database_service.validate_dump_header(tmp)
    except ValueError as exc:
        tmp.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"读取上传失败: {exc}") from exc

    try:
        if is_pg:
            summary = database_service.import_postgres(tmp, db, dump_is_custom=not str(file.filename or "").lower().endswith((".sql",)))
            return {"ok": True, "kind": kind, "summary": summary}
        summary = database_service.import_sqlite(tmp)
        return {"ok": True, "kind": kind, "summary": summary, "restart_required": True}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"导入失败: {exc}") from exc
    finally:
        tmp.unlink(missing_ok=True)
