"""管理员系统升级与版本检测端点 /api/v2/system/upgrade（AdminUser 守卫）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from app.core.deps import AdminUser, DBSession
from app.services import upgrade_service

router = APIRouter(prefix="/system/upgrade", tags=["system-upgrade"])


class UpgradeStartIn(BaseModel):
    target_version: str
    force_when_busy: bool = False


class UpgradeConfigPatchIn(BaseModel):
    backend_repo: str | None = None
    frontend_repo: str | None = None
    github_repo: str | None = None
    registry_mirror: str | None = None
    auto_check_enabled: bool | None = None


@router.get("/summary")
def upgrade_summary(admin: AdminUser, db: DBSession) -> dict[str, Any]:
    """轻量版本概览，供管理员顶栏/侧栏提醒使用。"""
    rel = upgrade_service.check_releases(db)
    updater_available, state = upgrade_service.probe_updater()
    return {
        "current_version": rel["current_version"],
        "latest_version": rel["latest_version"],
        "has_update": rel["has_update"],
        "auto_check_enabled": rel["config"]["auto_check_enabled"],
        "updater_available": updater_available,
        "in_progress": bool((state or {}).get("in_progress")),
        "phase": (state or {}).get("phase") or "idle",
    }


@router.get("/releases")
def list_releases(
    admin: AdminUser,
    db: DBSession,
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """检查 Docker Hub 与 GitHub Releases 的可用版本及更新日志。"""
    data = upgrade_service.check_releases(db, force_refresh=refresh)
    updater_available, _ = upgrade_service.probe_updater()
    data["updater_available"] = updater_available
    data["cli_guide"] = upgrade_service.build_cli_upgrade_guide(db, data["latest_version"])
    return data


@router.get("/preflight")
def preflight(admin: AdminUser, db: DBSession) -> dict[str, Any]:
    """检查升级前在途生图任务与时间轴渲染数量。"""
    return upgrade_service.inspect_preflight(db)


@router.get("/status")
def status_info(admin: AdminUser, db: DBSession) -> dict[str, Any]:
    """返回实时升级阶段、日志、上一版本回滚快照及手动 CLI 指令。"""
    return upgrade_service.get_upgrade_status(db)


@router.post("/start")
def start_upgrade(body: UpgradeStartIn, admin: AdminUser, db: DBSession) -> dict[str, Any]:
    """校验在途任务 -> 自动备份数据库 -> 交由独立 Updater 拉镜迁移重建。"""
    try:
        return upgrade_service.start_upgrade(
            db,
            target_version=body.target_version,
            force_when_busy=body.force_when_busy,
        )
    except upgrade_service.UpgradeConflictError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={"message": str(exc), **exc.detail},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@router.post("/rollback")
def rollback(admin: AdminUser, db: DBSession) -> dict[str, Any]:
    """回滚至上一次升级前记录的 Docker 镜像版本。"""
    try:
        return upgrade_service.start_rollback(db)
    except upgrade_service.UpgradeConflictError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={"message": str(exc), **exc.detail},
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@router.patch("/config")
def patch_config(body: UpgradeConfigPatchIn, admin: AdminUser, db: DBSession) -> dict[str, Any]:
    """保存升级镜像仓、镜像加速前缀及自动检查配置。"""
    return upgrade_service.save_upgrade_config(db, body.model_dump(exclude_none=True))
