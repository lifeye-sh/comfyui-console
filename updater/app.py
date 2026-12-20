"""ComfyUI Console 独立升级协调服务（Updater）。

通过挂载 `/var/run/docker.sock` 与共享数据目录 `/app/data`：
1. 接收来自 `backend` 的签名升级/回滚指令（`X-Updater-Token` 校验）；
2. 拉取目标版本的 backend / frontend 镜像；
3. 基于当前 backend 容器配置拉起一次性临时容器执行 `alembic upgrade head`；
4. 保留原卷挂载、环境变量、网络与端口重建 `backend` 与 `frontend` 容器；
5. 轮询探测 `/health`，失败或超时时自动回退上一版本镜像并记录状态到 `/app/data/upgrade/state.json`。
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, status
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("comfyui-updater")

DOCKER_SOCKET_PATH = os.environ.get("DOCKER_SOCKET_PATH", "/var/run/docker.sock")
DATA_DIR = Path(os.environ.get("COMFY_CONSOLE_DATA_DIR", "/app/data"))
STATE_FILE = DATA_DIR / "upgrade" / "state.json"
UPDATER_TOKEN = os.environ.get("COMFY_CONSOLE_UPDATER_TOKEN", "")
BACKEND_HEALTH_URL = os.environ.get("COMFY_CONSOLE_BACKEND_HEALTH_URL", "http://backend:8000/health")
FRONTEND_HEALTH_URL = os.environ.get("COMFY_CONSOLE_FRONTEND_HEALTH_URL", "http://frontend:80/")
HEALTH_TIMEOUT_SECONDS = int(os.environ.get("COMFY_CONSOLE_UPGRADE_HEALTH_TIMEOUT", "90"))

_lock = threading.Lock()
_state_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_state() -> dict[str, Any]:
    return {
        "phase": "idle",
        "in_progress": False,
        "target_version": None,
        "previous_version": None,
        "previous_backend_image": None,
        "previous_frontend_image": None,
        "target_backend_image": None,
        "target_frontend_image": None,
        "backup_file": None,
        "logs": [],
        "error": None,
        "started_at": None,
        "finished_at": None,
        "updated_at": _now_iso(),
    }


def read_state() -> dict[str, Any]:
    with _state_lock:
        if not STATE_FILE.exists():
            return default_state()
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            merged = {**default_state(), **(data if isinstance(data, dict) else {})}
            return merged
        except Exception:  # noqa: BLE001
            return default_state()


def write_state(patch: dict[str, Any], *, append_log: str | None = None) -> dict[str, Any]:
    with _state_lock:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        current = default_state()
        if STATE_FILE.exists():
            try:
                loaded = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    current.update(loaded)
            except Exception:  # noqa: BLE001
                pass
        current.update(patch)
        if append_log:
            logs = list(current.get("logs") or [])
            logs.append(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {append_log}")
            current["logs"] = logs[-80:]
        current["updated_at"] = _now_iso()
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_FILE)
        return current


class DockerEngineClient:
    """最小 Docker Engine REST API 客户端（支持 UDS 与注入自定义 httpx Transport 便于单测）。"""

    def __init__(self, socket_path: str = DOCKER_SOCKET_PATH, transport: httpx.BaseTransport | None = None):
        self.socket_path = socket_path
        self._transport = transport

    def _client(self, timeout: float = 60.0) -> httpx.Client:
        if self._transport is not None:
            return httpx.Client(base_url="http://docker", transport=self._transport, timeout=timeout)
        return httpx.Client(
            base_url="http://docker",
            transport=httpx.HTTPTransport(uds=self.socket_path),
            timeout=timeout,
        )

    def _req(self, method: str, path: str, *, timeout: float = 60.0, **kwargs: Any) -> httpx.Response:
        with self._client(timeout=timeout) as client:
            resp = client.request(method, path, **kwargs)
        if resp.status_code >= 400:
            detail = resp.text[:800]
            raise RuntimeError(f"Docker API {method} {path} 失败 ({resp.status_code}): {detail}")
        return resp

    def list_containers(self) -> list[dict[str, Any]]:
        return self._req("GET", "/containers/json?all=1").json()

    def inspect_container(self, container_id: str) -> dict[str, Any]:
        return self._req("GET", f"/containers/{container_id}/json").json()

    def pull_image(self, image: str) -> None:
        ref, tag = _split_image_tag(image)
        with self._client(timeout=600.0) as client:
            with client.stream("POST", "/images/create", params={"fromImage": ref, "tag": tag}) as resp:
                if resp.status_code >= 400:
                    body = resp.read().decode("utf-8", errors="replace")[:800]
                    raise RuntimeError(f"拉取镜像 {image} 失败 ({resp.status_code}): {body}")
                for line in resp.iter_lines():
                    if not line:
                        continue
                    try:
                        evt = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    if evt.get("error"):
                        raise RuntimeError(f"拉取镜像 {image} 失败: {evt['error']}")

    def create_container(self, body: dict[str, Any], name: str | None = None) -> str:
        params = {"name": name} if name else None
        resp = self._req("POST", "/containers/create", params=params, json=body)
        return str(resp.json()["Id"])

    def start_container(self, container_id: str) -> None:
        self._req("POST", f"/containers/{container_id}/start")

    def stop_container(self, container_id: str, wait_seconds: int = 15) -> None:
        with self._client(timeout=wait_seconds + 20) as client:
            resp = client.post(f"/containers/{container_id}/stop", params={"t": wait_seconds})
            if resp.status_code not in (200, 204, 304, 404):
                raise RuntimeError(f"停止容器 {container_id} 失败 ({resp.status_code}): {resp.text[:500]}")

    def rename_container(self, container_id: str, new_name: str) -> None:
        self._req("POST", f"/containers/{container_id}/rename", params={"name": new_name})

    def remove_container(self, container_id: str, force: bool = False) -> None:
        with self._client(timeout=30.0) as client:
            resp = client.delete(f"/containers/{container_id}", params={"force": "1" if force else "0"})
            if resp.status_code not in (200, 204, 404):
                raise RuntimeError(f"删除容器 {container_id} 失败 ({resp.status_code}): {resp.text[:500]}")

    def wait_container(self, container_id: str, timeout: float = 300.0) -> int:
        resp = self._req("POST", f"/containers/{container_id}/wait", timeout=timeout)
        return int(resp.json().get("StatusCode", 1))

    def container_logs(self, container_id: str) -> str:
        with self._client(timeout=20.0) as client:
            resp = client.get(
                f"/containers/{container_id}/logs",
                params={"stdout": "1", "stderr": "1", "tail": "120"},
            )
            return resp.text[-3000:]


def _split_image_tag(image: str) -> tuple[str, str]:
    last_slash = image.rfind("/")
    last_colon = image.rfind(":")
    if last_colon > last_slash:
        return image[:last_colon], image[last_colon + 1 :]
    return image, "latest"


def _extract_binds(info: dict[str, Any]) -> list[str]:
    host_cfg = info.get("HostConfig") or {}
    binds = list(host_cfg.get("Binds") or [])
    if binds:
        return binds
    derived: list[str] = []
    for mount in info.get("Mounts") or []:
        dest = mount.get("Destination")
        if not dest:
            continue
        mode = "rw" if mount.get("RW", True) else "ro"
        if mount.get("Type") == "bind" and mount.get("Source"):
            derived.append(f"{mount['Source']}:{dest}:{mode}")
        elif mount.get("Type") == "volume" and mount.get("Name"):
            derived.append(f"{mount['Name']}:{dest}:{mode}")
    return derived


def _build_networking_config(info: dict[str, Any]) -> dict[str, Any]:
    cid = str(info.get("Id") or "")
    networks = (info.get("NetworkSettings") or {}).get("Networks") or {}
    endpoints: dict[str, Any] = {}
    for net_name, cfg in networks.items():
        raw_aliases = cfg.get("Aliases") or []
        aliases = [a for a in raw_aliases if a and not cid.startswith(a)]
        endpoints[net_name] = {"Aliases": aliases} if aliases else {}
    return {"EndpointsConfig": endpoints} if endpoints else {}


def build_recreate_payload(old_info: dict[str, Any], new_image: str) -> dict[str, Any]:
    """根据运行中容器的 inspect 详情构建等价的新容器创建配置。"""
    cfg = old_info.get("Config") or {}
    host_cfg = old_info.get("HostConfig") or {}

    new_host_cfg: dict[str, Any] = {}
    binds = _extract_binds(old_info)
    if binds:
        new_host_cfg["Binds"] = binds
    for key in ("PortBindings", "RestartPolicy", "NetworkMode", "ExtraHosts"):
        if host_cfg.get(key):
            new_host_cfg[key] = host_cfg[key]

    payload: dict[str, Any] = {
        "Image": new_image,
        "Env": list(cfg.get("Env") or []),
        "Labels": dict(cfg.get("Labels") or {}),
        "HostConfig": new_host_cfg,
    }
    for key in ("ExposedPorts", "WorkingDir", "User", "StopSignal"):
        if cfg.get(key):
            payload[key] = cfg[key]

    net_cfg = _build_networking_config(old_info)
    if net_cfg:
        payload["NetworkingConfig"] = net_cfg
    return payload


def build_migration_payload(backend_info: dict[str, Any], new_backend_image: str) -> dict[str, Any]:
    """基于 backend 容器的环境/挂载/网络构建一次性 alembic upgrade head 容器配置。"""
    cfg = backend_info.get("Config") or {}
    host_cfg = backend_info.get("HostConfig") or {}
    new_host_cfg: dict[str, Any] = {}
    binds = _extract_binds(backend_info)
    if binds:
        new_host_cfg["Binds"] = binds
    for key in ("NetworkMode", "ExtraHosts"):
        if host_cfg.get(key):
            new_host_cfg[key] = host_cfg[key]

    payload: dict[str, Any] = {
        "Image": new_backend_image,
        "Cmd": ["alembic", "upgrade", "head"],
        "WorkingDir": cfg.get("WorkingDir") or "/app",
        "Env": list(cfg.get("Env") or []),
        "HostConfig": new_host_cfg,
    }
    net_cfg = _build_networking_config(backend_info)
    if net_cfg:
        payload["NetworkingConfig"] = net_cfg
    return payload


def discover_service_containers(docker: DockerEngineClient) -> tuple[dict[str, Any], dict[str, Any]]:
    """通过 Compose 标签（优先匹配 updater 自身所在 project）定位 backend 与 frontend 容器。"""
    containers = docker.list_containers()
    own_project: str | None = None
    hostname = os.environ.get("HOSTNAME", "").strip()
    if hostname:
        for c in containers:
            cid = str(c.get("Id") or "")
            if cid.startswith(hostname) or c.get("Id") == hostname:
                own_project = (c.get("Labels") or {}).get("com.docker.compose.project")
                break

    def _find(service_name: str) -> dict[str, Any]:
        candidates = []
        for c in containers:
            labels = c.get("Labels") or {}
            if labels.get("com.docker.compose.service") == service_name:
                if own_project is None or labels.get("com.docker.compose.project") == own_project:
                    candidates.append(c)
        if not candidates:
            for c in containers:
                names = [n.lstrip("/") for n in (c.get("Names") or [])]
                if any(service_name in n and "comfyui-console" in n for n in names):
                    candidates.append(c)
        if not candidates:
            raise RuntimeError(f"未找到运行中的 {service_name} 容器")
        running = [c for c in candidates if c.get("State") == "running"]
        chosen = running[0] if running else candidates[0]
        return docker.inspect_container(str(chosen["Id"]))

    return _find("backend"), _find("frontend")


def recreate_container_safely(docker: DockerEngineClient, old_info: dict[str, Any], new_image: str) -> str:
    """停旧容器 → 临时重命名旧容器 → 按原配置以新镜像启动 → 失败瞬时还原旧容器。"""
    old_id = str(old_info["Id"])
    orig_name = str(old_info.get("Name") or "").lstrip("/")
    if not orig_name:
        raise RuntimeError("容器名称为空，无法重建")
    backup_name = f"{orig_name}_rollback_{int(time.time())}"
    payload = build_recreate_payload(old_info, new_image)

    docker.stop_container(old_id)
    docker.rename_container(old_id, backup_name)
    new_id = ""
    try:
        new_id = docker.create_container(payload, name=orig_name)
        docker.start_container(new_id)
    except Exception:
        if new_id:
            try:
                docker.remove_container(new_id, force=True)
            except Exception:  # noqa: BLE001
                pass
        try:
            docker.rename_container(old_id, orig_name)
            docker.start_container(old_id)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to restore original container %s", orig_name)
        raise

    try:
        docker.remove_container(old_id)
    except Exception:  # noqa: BLE001
        logger.warning("Cleanup of old container %s (%s) skipped", old_id, backup_name)
    return new_id


def wait_for_health(
    expected_version: str | None = None,
    *,
    timeout_seconds: int = HEALTH_TIMEOUT_SECONDS,
    backend_url: str = BACKEND_HEALTH_URL,
    frontend_url: str = FRONTEND_HEALTH_URL,
    http_client_factory: Any = None,
) -> tuple[bool, str]:
    deadline = time.monotonic() + timeout_seconds
    last_err = "超时未响应"
    factory = http_client_factory or (lambda: httpx.Client(timeout=5.0))
    while time.monotonic() < deadline:
        try:
            with factory() as client:
                b_resp = client.get(backend_url)
                if b_resp.status_code == 200:
                    data = b_resp.json()
                    if data.get("status") == "ok":
                        ver = str(data.get("version") or "")
                        if expected_version and expected_version not in ("latest",) and ver and ver != expected_version:
                            last_err = f"版本号不匹配（期望 {expected_version}，实际 {ver}）"
                        else:
                            f_resp = client.get(frontend_url)
                            if f_resp.status_code < 400:
                                return True, ver or str(expected_version or "")
                            last_err = f"frontend 返回 HTTP {f_resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
        time.sleep(2.0)
    return False, last_err


def execute_upgrade_job(
    *,
    target_version: str,
    target_backend_image: str,
    target_frontend_image: str,
    current_version: str | None = None,
    backup_file: str | None = None,
    skip_migration: bool = False,
    docker: DockerEngineClient | None = None,
    health_checker: Any = None,
) -> None:
    docker = docker or DockerEngineClient()
    health_fn = health_checker or wait_for_health
    prev_backend_image: str | None = None
    prev_frontend_image: str | None = None
    migrated = False

    try:
        write_state(
            {
                "phase": "pulling",
                "in_progress": True,
                "target_version": target_version,
                "previous_version": current_version,
                "target_backend_image": target_backend_image,
                "target_frontend_image": target_frontend_image,
                "backup_file": backup_file,
                "error": None,
                "finished_at": None,
            },
            append_log=f"检查运行中容器并开始拉取目标镜像（{target_version}）",
        )
        backend_info, frontend_info = discover_service_containers(docker)
        prev_backend_image = str((backend_info.get("Config") or {}).get("Image") or "")
        prev_frontend_image = str((frontend_info.get("Config") or {}).get("Image") or "")
        write_state(
            {
                "previous_backend_image": prev_backend_image,
                "previous_frontend_image": prev_frontend_image,
            }
        )

        docker.pull_image(target_backend_image)
        write_state({}, append_log=f"已拉取后端镜像：{target_backend_image}")
        docker.pull_image(target_frontend_image)
        write_state({}, append_log=f"已拉取前端镜像：{target_frontend_image}")

        if not skip_migration:
            write_state({"phase": "migrating"}, append_log="正在临时容器中执行 alembic upgrade head 数据库迁移…")
            mig_payload = build_migration_payload(backend_info, target_backend_image)
            mig_id = docker.create_container(mig_payload, name=f"comfyui-upgrade-migrate-{int(time.time())}")
            try:
                docker.start_container(mig_id)
                exit_code = docker.wait_container(mig_id, timeout=300.0)
                if exit_code != 0:
                    logs = docker.container_logs(mig_id)
                    raise RuntimeError(f"Alembic 迁移失败 (exit={exit_code}): {logs}")
                migrated = True
            finally:
                try:
                    docker.remove_container(mig_id, force=True)
                except Exception:  # noqa: BLE001
                    pass
            write_state({}, append_log="数据库结构迁移完成")

        write_state({"phase": "recreating"}, append_log="正在按原配置重建 backend 与 frontend 容器…")
        recreate_container_safely(docker, backend_info, target_backend_image)
        recreate_container_safely(docker, frontend_info, target_frontend_image)
        write_state({"phase": "verifying"}, append_log="新容器已启动，正在校验 /health 与前端可用性…")

        expected_ver = target_version.lstrip("v") if target_version != "latest" else None
        ok, detail = health_fn(expected_version=expected_ver)
        if not ok:
            raise RuntimeError(f"新版本健康校验失败：{detail}")

        write_state(
            {
                "phase": "succeeded",
                "in_progress": False,
                "finished_at": _now_iso(),
            },
            append_log=f"升级成功！当前运行版本：{detail or target_version}",
        )
    except Exception as exc:  # noqa: BLE001
        err_msg = str(exc)
        logger.exception("Upgrade failed: %s", err_msg)
        if prev_backend_image and prev_frontend_image and read_state().get("phase") in ("recreating", "verifying"):
            write_state({"phase": "rolling_back"}, append_log=f"升级验证异常（{err_msg}），正在自动回退旧版镜像…")
            try:
                b_now, f_now = discover_service_containers(docker)
                recreate_container_safely(docker, b_now, prev_backend_image)
                recreate_container_safely(docker, f_now, prev_frontend_image)
                write_state(
                    {
                        "phase": "rolled_back",
                        "in_progress": False,
                        "error": err_msg,
                        "finished_at": _now_iso(),
                    },
                    append_log="已自动回退至升级前镜像；如已变更库表结构，请结合备份文件确认数据状态",
                )
                return
            except Exception as rb_exc:  # noqa: BLE001
                err_msg = f"{err_msg}（自动回退亦失败：{rb_exc}）"

        write_state(
            {
                "phase": "failed",
                "in_progress": False,
                "error": err_msg,
                "finished_at": _now_iso(),
            },
            append_log=f"升级失败：{err_msg}",
        )
    finally:
        if _lock.locked():
            _lock.release()


def execute_rollback_job(
    *,
    backend_image: str,
    frontend_image: str,
    target_version: str | None = None,
    docker: DockerEngineClient | None = None,
    health_checker: Any = None,
) -> None:
    docker = docker or DockerEngineClient()
    health_fn = health_checker or wait_for_health
    try:
        write_state(
            {
                "phase": "rolling_back",
                "in_progress": True,
                "error": None,
                "finished_at": None,
            },
            append_log=f"开始回滚镜像至 {target_version or backend_image}",
        )
        backend_info, frontend_info = discover_service_containers(docker)
        docker.pull_image(backend_image)
        docker.pull_image(frontend_image)
        recreate_container_safely(docker, backend_info, backend_image)
        recreate_container_safely(docker, frontend_info, frontend_image)
        ok, detail = health_fn(expected_version=None)
        if not ok:
            raise RuntimeError(f"回滚后健康检查失败：{detail}")
        write_state(
            {
                "phase": "rolled_back",
                "in_progress": False,
                "finished_at": _now_iso(),
            },
            append_log=f"已回滚并恢复服务运行（{detail or target_version or 'OK'}）",
        )
    except Exception as exc:  # noqa: BLE001
        write_state(
            {
                "phase": "failed",
                "in_progress": False,
                "error": str(exc),
                "finished_at": _now_iso(),
            },
            append_log=f"回滚失败：{exc}",
        )
    finally:
        if _lock.locked():
            _lock.release()


app = FastAPI(title="comfyui-console-updater", version="0.4.0")


class UpgradeStartIn(BaseModel):
    target_version: str
    target_backend_image: str
    target_frontend_image: str
    current_version: str | None = None
    backup_file: str | None = None


class RollbackIn(BaseModel):
    backend_image: str | None = None
    frontend_image: str | None = None
    target_version: str | None = None


def _verify_token(x_updater_token: str | None) -> None:
    if not UPDATER_TOKEN:
        return
    if not x_updater_token or not hmac.compare_digest(x_updater_token, UPDATER_TOKEN):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid updater token")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "service": "comfyui-console-updater"}


@app.get("/status")
def get_status(x_updater_token: str | None = Header(default=None)) -> dict[str, Any]:
    _verify_token(x_updater_token)
    return read_state()


@app.post("/jobs/upgrade")
def start_upgrade(body: UpgradeStartIn, x_updater_token: str | None = Header(default=None)) -> dict[str, Any]:
    _verify_token(x_updater_token)
    if not _lock.acquire(blocking=False):
        raise HTTPException(status.HTTP_409_CONFLICT, "已有升级或回滚任务正在进行中")
    snapshot = write_state(
        {
            "phase": "starting",
            "in_progress": True,
            "target_version": body.target_version,
            "previous_version": body.current_version,
            "target_backend_image": body.target_backend_image,
            "target_frontend_image": body.target_frontend_image,
            "backup_file": body.backup_file,
            "logs": [],
            "error": None,
            "started_at": _now_iso(),
            "finished_at": None,
        },
        append_log=f"收到升级请求：目标版本 {body.target_version}",
    )
    threading.Thread(
        target=execute_upgrade_job,
        kwargs={
            "target_version": body.target_version,
            "target_backend_image": body.target_backend_image,
            "target_frontend_image": body.target_frontend_image,
            "current_version": body.current_version,
            "backup_file": body.backup_file,
        },
        daemon=True,
    ).start()
    return snapshot


@app.post("/jobs/rollback")
def start_rollback(body: RollbackIn, x_updater_token: str | None = Header(default=None)) -> dict[str, Any]:
    _verify_token(x_updater_token)
    cur = read_state()
    backend_img = body.backend_image or cur.get("previous_backend_image")
    frontend_img = body.frontend_image or cur.get("previous_frontend_image")
    if not backend_img or not frontend_img:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "暂无可回滚的历史镜像记录")
    if not _lock.acquire(blocking=False):
        raise HTTPException(status.HTTP_409_CONFLICT, "已有升级或回滚任务正在进行中")
    target_ver = body.target_version or cur.get("previous_version")
    snapshot = write_state(
        {
            "phase": "rolling_back",
            "in_progress": True,
            "error": None,
            "started_at": _now_iso(),
            "finished_at": None,
        },
        append_log=f"收到回滚请求：{target_ver or backend_img}",
    )
    threading.Thread(
        target=execute_rollback_job,
        kwargs={
            "backend_image": backend_img,
            "frontend_image": frontend_img,
            "target_version": target_ver,
        },
        daemon=True,
    ).start()
    return snapshot
