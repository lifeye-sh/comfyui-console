"""系统升级管理服务：版本检查、在途任务预检、自动数据库备份、Updater 编排与回滚。"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import __version__
from app.config import BACKEND_DIR, settings
from app.models import FreeCanvasTimelineRender, Setting, Task
from app.services import database_service

UPGRADE_SETTING_KEY = "system_upgrade_config"
UPGRADE_STATE_FILE = BACKEND_DIR / "data" / "upgrade" / "state.json"
CACHE_TTL_SECONDS = 300.0
ERROR_CACHE_TTL_SECONDS = 300.0
SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")

_release_cache: dict[str, Any] = {
    "key": None,
    "expires_at": 0.0,
    "data": None,
}

ACTIVE_TASK_STATUSES = ("PENDING", "QUEUED", "DISPATCHING", "RUNNING", "FINALIZING")
ACTIVE_RENDER_STATUSES = ("queued", "running")


class UpgradeConflictError(RuntimeError):
    """在途任务阻塞、任务并发或 Updater 不可用时抛出。"""

    def __init__(self, message: str, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.detail = detail or {}


def parse_semver(tag: str) -> tuple[int, int, int] | None:
    m = SEMVER_RE.match(str(tag or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def normalize_version_tag(tag: str) -> str:
    raw = str(tag or "").strip()
    if raw == "latest":
        return "latest"
    parsed = parse_semver(raw)
    if parsed:
        return f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
    return raw


def is_newer_version(candidate: str, current: str) -> bool:
    cand_v = parse_semver(candidate)
    cur_v = parse_semver(current)
    if cand_v is None or cur_v is None:
        return False
    return cand_v > cur_v


def apply_registry_prefix(repo: str, mirror: str) -> str:
    clean_repo = str(repo or "").strip().strip("/")
    clean_mirror = str(mirror or "").strip()
    if not clean_mirror:
        return clean_repo
    clean_mirror = clean_mirror.removeprefix("https://").removeprefix("http://").strip("/")
    if clean_repo.startswith(f"{clean_mirror}/"):
        return clean_repo
    return f"{clean_mirror}/{clean_repo}"


def get_upgrade_config(db: Session) -> dict[str, Any]:
    row = db.get(Setting, UPGRADE_SETTING_KEY)
    stored = row.value if row and isinstance(row.value, dict) else {}
    return {
        "backend_repo": str(stored.get("backend_repo") or settings.upgrade_backend_repo).strip(),
        "frontend_repo": str(stored.get("frontend_repo") or settings.upgrade_frontend_repo).strip(),
        "github_repo": str(stored.get("github_repo") or settings.upgrade_github_repo).strip(),
        "registry_mirror": str(
            stored.get("registry_mirror")
            if "registry_mirror" in stored
            else settings.upgrade_registry_mirror
        ).strip(),
        "auto_check_enabled": bool(stored.get("auto_check_enabled", True)),
    }


def save_upgrade_config(db: Session, patch: dict[str, Any]) -> dict[str, Any]:
    cur = get_upgrade_config(db)
    for key in ("backend_repo", "frontend_repo", "github_repo", "registry_mirror"):
        if key in patch and patch[key] is not None:
            val = str(patch[key]).strip()
            if key == "registry_mirror":
                val = val.removeprefix("https://").removeprefix("http://").strip("/")
            cur[key] = val
    if "auto_check_enabled" in patch and patch["auto_check_enabled"] is not None:
        cur["auto_check_enabled"] = bool(patch["auto_check_enabled"])

    row = db.get(Setting, UPGRADE_SETTING_KEY)
    if row:
        row.value = cur
    else:
        db.add(Setting(key=UPGRADE_SETTING_KEY, value=cur))
    db.commit()
    invalidate_release_cache()
    return cur


def invalidate_release_cache() -> None:
    _release_cache["key"] = None
    _release_cache["expires_at"] = 0.0
    _release_cache["data"] = None


def _fetch_docker_hub_tags(client: httpx.Client, repo: str) -> dict[str, dict[str, Any]]:
    clean_repo = repo.strip().strip("/")
    # 若带加速域名，仍向 hub.docker.com 官方 API 查询公开 tag 元数据（镜像拉取走加速域）
    parts = [p for p in clean_repo.split("/") if p]
    if len(parts) >= 2:
        hub_path = "/".join(parts[-2:])
    else:
        hub_path = f"library/{parts[0]}" if parts else clean_repo
    url = f"https://hub.docker.com/v2/repositories/{hub_path}/tags/"
    resp = client.get(url, params={"page_size": 50})
    resp.raise_for_status()
    out: dict[str, dict[str, Any]] = {}
    for row in resp.json().get("results") or []:
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        out[name] = {
            "name": name,
            "last_updated": row.get("last_updated") or row.get("tag_last_pushed"),
            "digest": row.get("digest"),
        }
    return out


def _fetch_github_releases(client: httpx.Client, github_repo: str) -> tuple[bool, dict[str, dict[str, Any]]]:
    if not github_repo or "/" not in github_repo:
        return False, {}
    try:
        resp = client.get(
            f"https://api.github.com/repos/{github_repo}/releases",
            params={"per_page": 15},
            headers={"Accept": "application/vnd.github+json"},
            timeout=2.5,
        )
        if resp.status_code >= 400:
            return False, {}
        notes: dict[str, dict[str, Any]] = {}
        for rel in resp.json() or []:
            tag = str(rel.get("tag_name") or "").strip()
            norm = normalize_version_tag(tag)
            if not norm:
                continue
            notes[norm] = {
                "title": rel.get("name") or tag,
                "notes": rel.get("body") or "",
                "published_at": rel.get("published_at"),
                "url": rel.get("html_url"),
            }
        return True, notes
    except Exception:  # noqa: BLE001
        return False, {}


def check_releases(
    db: Session,
    *,
    force_refresh: bool = False,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    cfg = get_upgrade_config(db)
    cache_key = f"{cfg['backend_repo']}|{cfg['frontend_repo']}|{cfg['github_repo']}"
    now = time.monotonic()
    if (
        not force_refresh
        and http_client is None
        and _release_cache["key"] == cache_key
        and _release_cache["expires_at"] > now
        and _release_cache["data"] is not None
    ):
        cached = dict(_release_cache["data"])
        cached["config"] = cfg
        return cached

    current_version = __version__
    hub_error: str | None = None
    backend_tags: dict[str, dict[str, Any]] = {}
    frontend_tags: dict[str, dict[str, Any]] = {}
    github_reachable = False
    github_notes: dict[str, dict[str, Any]] = {}

    own_client = http_client is None
    if own_client:
        def _fetch_hub_one(repo_name: str) -> dict[str, dict[str, Any]]:
            with httpx.Client(timeout=3.5) as c:
                return _fetch_docker_hub_tags(c, repo_name)

        def _fetch_gh() -> tuple[bool, dict[str, dict[str, Any]]]:
            with httpx.Client(timeout=2.5) as c:
                return _fetch_github_releases(c, cfg["github_repo"])

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_backend = pool.submit(_fetch_hub_one, cfg["backend_repo"])
            f_frontend = pool.submit(_fetch_hub_one, cfg["frontend_repo"])
            f_github = pool.submit(_fetch_gh)
            try:
                backend_tags = f_backend.result()
                frontend_tags = f_frontend.result()
            except Exception as exc:  # noqa: BLE001
                hub_error = f"查询 Docker Hub 版本列表失败：{exc}"
            try:
                github_reachable, github_notes = f_github.result()
            except Exception:  # noqa: BLE001
                github_reachable, github_notes = False, {}
    else:
        try:
            backend_tags = _fetch_docker_hub_tags(http_client, cfg["backend_repo"])
            frontend_tags = _fetch_docker_hub_tags(http_client, cfg["frontend_repo"])
        except Exception as exc:  # noqa: BLE001
            hub_error = f"查询 Docker Hub 版本列表失败：{exc}"
        github_reachable, github_notes = _fetch_github_releases(http_client, cfg["github_repo"])

    common_names = set(backend_tags.keys()) & set(frontend_tags.keys())
    semver_tags: list[tuple[tuple[int, int, int], str]] = []
    for name in common_names:
        parsed = parse_semver(name)
        if parsed:
            semver_tags.append((parsed, name))
    semver_tags.sort(key=lambda pair: pair[0], reverse=True)

    releases: list[dict[str, Any]] = []
    for _, tag_name in semver_tags:
        norm = normalize_version_tag(tag_name)
        rel_note = github_notes.get(norm) or {}
        b_meta = backend_tags.get(tag_name) or {}
        f_meta = frontend_tags.get(tag_name) or {}
        releases.append(
            {
                "version": norm,
                "tag": tag_name,
                "is_current": norm == normalize_version_tag(current_version),
                "is_newer": is_newer_version(norm, current_version),
                "published_at": rel_note.get("published_at") or b_meta.get("last_updated") or f_meta.get("last_updated"),
                "title": rel_note.get("title") or f"v{norm}",
                "notes": rel_note.get("notes") or "",
                "url": rel_note.get("url"),
                "backend_digest": b_meta.get("digest"),
                "frontend_digest": f_meta.get("digest"),
            }
        )

    latest_version = releases[0]["version"] if releases else normalize_version_tag(current_version)
    has_update = is_newer_version(latest_version, current_version)
    latest_entry = next((r for r in releases if r["version"] == latest_version), None)

    result = {
        "current_version": normalize_version_tag(current_version),
        "latest_version": latest_version,
        "has_update": has_update,
        "has_latest_tag": "latest" in common_names,
        "latest_tag_updated_at": (backend_tags.get("latest") or {}).get("last_updated"),
        "latest_notes": latest_entry.get("notes") if latest_entry else "",
        "releases": releases,
        "github_reachable": github_reachable,
        "hub_error": hub_error,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "config": cfg,
    }
    if http_client is None:
        ttl = ERROR_CACHE_TTL_SECONDS if hub_error else CACHE_TTL_SECONDS
        _release_cache["key"] = cache_key
        _release_cache["expires_at"] = now + ttl
        _release_cache["data"] = result
    return result


def read_local_state() -> dict[str, Any] | None:
    if not UPGRADE_STATE_FILE.exists():
        return None
    try:
        data = json.loads(UPGRADE_STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def probe_updater(http_client: httpx.Client | None = None) -> tuple[bool, dict[str, Any] | None]:
    updater_url = settings.updater_url.strip().rstrip("/")
    local_state = read_local_state()
    if not updater_url:
        return False, local_state

    headers = {"X-Updater-Token": settings.updater_token} if settings.updater_token else {}
    own = http_client is None
    client = http_client or httpx.Client(timeout=3.0)
    try:
        resp = client.get(f"{updater_url}/status", headers=headers)
        if resp.status_code == 200:
            return True, resp.json()
        return False, local_state
    except Exception:  # noqa: BLE001
        return False, local_state
    finally:
        if own:
            client.close()


def inspect_preflight(db: Session) -> dict[str, Any]:
    busy_tasks = int(
        db.scalar(select(func.count()).select_from(Task).where(Task.status.in_(ACTIVE_TASK_STATUSES))) or 0
    )
    busy_renders = int(
        db.scalar(
            select(func.count())
            .select_from(FreeCanvasTimelineRender)
            .where(FreeCanvasTimelineRender.status.in_(ACTIVE_RENDER_STATUSES))
        )
        or 0
    )
    total_busy = busy_tasks + busy_renders
    warning = (
        f"当前有 {busy_tasks} 个生成任务、{busy_renders} 个视频渲染任务正在执行或排队，建议等待完成后升级，或勾选强制立即升级。"
        if total_busy > 0
        else None
    )
    return {
        "busy_tasks": busy_tasks,
        "busy_renders": busy_renders,
        "total_busy": total_busy,
        "can_upgrade_cleanly": total_busy == 0,
        "warning": warning,
    }


def _create_pre_upgrade_backup(db: Session, target_version: str) -> str:
    path, _, _ = database_service.export_database(db)
    safe_ver = re.sub(r"[^a-zA-Z0-9._-]", "_", target_version)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    renamed = path.parent / f"pre_upgrade_{normalize_version_tag(__version__)}_to_{safe_ver}_{ts}{path.suffix}"
    try:
        path.replace(renamed)
        return renamed.name
    except Exception:  # noqa: BLE001
        return path.name


def build_cli_upgrade_guide(db: Session, target_version: str = "latest") -> str:
    cfg = get_upgrade_config(db)
    tag = normalize_version_tag(target_version) if target_version else "latest"
    backend_img = f"{apply_registry_prefix(cfg['backend_repo'], cfg['registry_mirror'])}:{tag}"
    frontend_img = f"{apply_registry_prefix(cfg['frontend_repo'], cfg['registry_mirror'])}:{tag}"
    return "\n".join(
        [
            "# 1. 拉取目标版本镜像",
            f"docker pull {backend_img}",
            f"docker pull {frontend_img}",
            "# 2. 执行数据库迁移（升级前建议先在“数据管理”导出备份）",
            "docker compose -f docker-compose.hub.yml run --rm --no-deps backend alembic upgrade head",
            "# 3. 启动或滚动更新服务",
            f"COMFY_VERSION={tag} docker compose -f docker-compose.hub.yml up -d backend frontend",
        ]
    )


def get_upgrade_status(db: Session, http_client: httpx.Client | None = None) -> dict[str, Any]:
    updater_available, state = probe_updater(http_client=http_client)
    state_dict = state or {
        "phase": "idle",
        "in_progress": False,
        "target_version": None,
        "previous_version": None,
        "previous_backend_image": None,
        "previous_frontend_image": None,
        "backup_file": None,
        "logs": [],
        "error": None,
    }
    can_rollback = bool(
        updater_available
        and not state_dict.get("in_progress")
        and state_dict.get("previous_backend_image")
        and state_dict.get("previous_frontend_image")
    )
    return {
        "current_version": normalize_version_tag(__version__),
        "updater_available": updater_available,
        "can_rollback": can_rollback,
        "cli_guide": build_cli_upgrade_guide(db, state_dict.get("target_version") or "latest"),
        "state": state_dict,
    }


def start_upgrade(
    db: Session,
    *,
    target_version: str,
    force_when_busy: bool = False,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    raw_tag = str(target_version or "").strip()
    if not raw_tag or any(ch in raw_tag for ch in (" ", "/", ":", "\n", "\r")):
        raise ValueError("目标版本号格式无效")
    clean_tag = raw_tag

    updater_url = settings.updater_url.strip().rstrip("/")
    updater_available, cur_state = probe_updater(http_client=http_client)
    if not updater_url or not updater_available:
        raise UpgradeConflictError(
            "当前环境未接入自动化 Updater 容器，请参考页面中的 Docker 命令手动升级或使用 docker-compose.hub.yml 部署",
            detail={"updater_available": False},
        )
    if cur_state and cur_state.get("in_progress"):
        raise UpgradeConflictError("已有升级任务正在执行中，请等待完成", detail={"in_progress": True})

    preflight = inspect_preflight(db)
    if preflight["total_busy"] > 0 and not force_when_busy:
        raise UpgradeConflictError(preflight["warning"] or "存在运行中的任务", detail=preflight)

    backup_name = _create_pre_upgrade_backup(db, clean_tag)
    cfg = get_upgrade_config(db)
    target_backend_image = f"{apply_registry_prefix(cfg['backend_repo'], cfg['registry_mirror'])}:{clean_tag}"
    target_frontend_image = f"{apply_registry_prefix(cfg['frontend_repo'], cfg['registry_mirror'])}:{clean_tag}"

    headers = {"X-Updater-Token": settings.updater_token} if settings.updater_token else {}
    own = http_client is None
    client = http_client or httpx.Client(timeout=15.0)
    try:
        resp = client.post(
            f"{updater_url}/jobs/upgrade",
            headers=headers,
            json={
                "target_version": clean_tag,
                "target_backend_image": target_backend_image,
                "target_frontend_image": target_frontend_image,
                "current_version": normalize_version_tag(__version__),
                "backup_file": backup_name,
            },
        )
        if resp.status_code == 409:
            raise UpgradeConflictError("Updater 正忙，请稍后重试", detail={"in_progress": True})
        if resp.status_code >= 400:
            raise RuntimeError(f"触发升级失败 ({resp.status_code}): {resp.text[:400]}")
        state = resp.json()
    finally:
        if own:
            client.close()

    return {
        "ok": True,
        "backup_file": backup_name,
        "target_version": clean_tag,
        "state": state,
    }


def start_rollback(db: Session, *, http_client: httpx.Client | None = None) -> dict[str, Any]:
    updater_url = settings.updater_url.strip().rstrip("/")
    updater_available, cur_state = probe_updater(http_client=http_client)
    if not updater_url or not updater_available:
        raise UpgradeConflictError("当前环境未接入 Updater 容器，无法自动回滚")
    if cur_state and cur_state.get("in_progress"):
        raise UpgradeConflictError("已有升级或回滚任务正在执行中")
    if not (cur_state and cur_state.get("previous_backend_image") and cur_state.get("previous_frontend_image")):
        raise UpgradeConflictError("暂无可回滚的历史版本镜像记录")

    headers = {"X-Updater-Token": settings.updater_token} if settings.updater_token else {}
    own = http_client is None
    client = http_client or httpx.Client(timeout=15.0)
    try:
        resp = client.post(
            f"{updater_url}/jobs/rollback",
            headers=headers,
            json={
                "backend_image": cur_state["previous_backend_image"],
                "frontend_image": cur_state["previous_frontend_image"],
                "target_version": cur_state.get("previous_version"),
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"触发回滚失败 ({resp.status_code}): {resp.text[:400]}")
        return {"ok": True, "state": resp.json()}
    finally:
        if own:
            client.close()
