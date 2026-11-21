"""V5 自由画布 Run 服务（RFC §13.2）：生成节点 → 平台批次 → 产物回写 content 节点。"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Batch,
    FreeCanvasBoard,
    FreeCanvasEdge,
    FreeCanvasNode,
    Resource,
    Task,
    TaskResource,
    Workflow,
    WorkflowVersion,
)
from app.schemas.schemas import BatchCreateIn, BatchRowIn
from app.services import batch_service
from app.short_drama.free_canvas_service import (
    BoardNotFoundError,
    ValidationError,
    _load_board,
)

logger = logging.getLogger(__name__)

CANVAS_REF_KEY = "__canvas_ref"


class RunError(Exception):
    pass


def _resource_media_type(db: Session, resource_id: int) -> str | None:
    resource = db.get(Resource, resource_id)
    if not resource or resource.deleted_at is not None:
        return None
    return resource.media_type


def _workflow_version_active(db: Session, version_id: int) -> WorkflowVersion | None:
    version = db.get(WorkflowVersion, version_id)
    if not version:
        return None
    workflow = db.get(Workflow, version.workflow_id)
    if not workflow or workflow.status != "active":
        return None
    return version


def _workflow_type_id(db: Session, version: WorkflowVersion) -> int | None:
    """工作流绑定的生成类型（批次/任务大类，任务管理中显示用）。"""
    workflow = db.get(Workflow, version.workflow_id)
    return workflow.generation_type_id if workflow else None


def _prompt_text_key(param_schema: list[dict] | None) -> str | None:
    """找 schema 里承载主提示词的 text/textarea 键。

    画布生成节点的提示词统一写在 payload.prompt；提交时按 schema 映射到真实键
    （如 `text`/`prompt`/`user_prompt`），与生成页 promptParameter() 的选键口径一致：
    负面提示词不承接主提示词；有 required 的优先。
    """
    specs: list[dict] = []
    for spec in param_schema or []:
        if not isinstance(spec, dict):
            continue
        if spec.get("type") not in ("text", "textarea"):
            continue
        key = str(spec.get("key") or "").strip()
        if not key:
            continue
        specs.append(spec)
    if not specs:
        return None

    def _rank(spec: dict) -> int:
        text = f"{spec.get('key') or ''} {spec.get('label') or ''}".lower()
        if "negative" in text or "负" in text:
            return 3
        if any(word in text for word in ("prompt", "text", "提示")):
            return 0 if spec.get("required") else 1
        return 2 if spec.get("required") else 4

    ordered = sorted(specs, key=_rank)
    return str(ordered[0]["key"])


def _fill_param_defaults(db: Session, params: dict[str, Any], param_schema: list[dict] | None) -> None:
    """按 param_schema 补默认值（与生成页 workflowDefaults 行为对齐）。

    画布节点 params 只存用户手填项；媒体键由连线注入、seed 由 build_prompt 随机补，
    这里跳过。select 无 spec.default 时取选项默认值（settings 的 {key}_default）。
    text/textarea 默认值为空串时不补——required 校验会给用户明确的报错文案。
    """
    from app.services.generation_type_service import get_select_default

    for spec in param_schema or []:
        if not isinstance(spec, dict):
            continue
        kind = str(spec.get("type") or "")
        key = str(spec.get("key") or "").strip()
        if not key or kind in ("image", "video", "audio", "seed"):
            continue
        existing = params.get(key)
        if existing not in (None, "", []):
            continue
        value = spec.get("default")
        if value in (None, "") and kind == "select" and spec.get("options_from"):
            value = get_select_default(db, str(spec.get("options_from")))
        if value in (None, ""):
            continue
        if kind in ("text", "textarea") and not str(value).strip():
            continue
        if kind in ("int", "float", "slider") and isinstance(value, str):
            try:
                value = int(value) if kind == "int" else float(value)
            except (TypeError, ValueError):
                continue
        params[key] = value


def _coerce_param_values(params: dict[str, Any], param_schema: list[dict] | None) -> None:
    """把画布节点 params 里用户手填的字符串值转换为 schema 期望的类型。

    画布参数面板是简化表单，历史值（或未来其他入口）可能存 '0.9'/'15' 这类字符串，
    validate_task_params 对 int/float/size 是严格类型校验（字符串直接报"必须是数字"/
    "不是有效尺寸"）。这里按 schema 宽进严出：数字类型转数值、size 转 WxH 规范串、
    bool 转开关；无法转换的保留原值（让 validate 给出报错文案）。
    """
    for spec in param_schema or []:
        if not isinstance(spec, dict):
            continue
        kind = str(spec.get("type") or "")
        key = str(spec.get("key") or "").strip()
        if not key or key not in params:
            continue
        value = params[key]
        if value in (None, "", []):
            continue
        if kind in ("int", "seed") and not isinstance(value, bool):
            try:
                params[key] = int(float(str(value)))
            except (TypeError, ValueError):
                continue
        elif kind in ("float", "slider") and not isinstance(value, bool):
            if isinstance(value, str):
                try:
                    params[key] = float(value)
                except (TypeError, ValueError):
                    continue
        elif kind == "bool" and isinstance(value, str):
            params[key] = value.strip().lower() in ("1", "true", "是", "开", "on", "yes")
        elif kind == "size" and isinstance(value, str):
            from app.comfy.prompt_builder import parse_size_value

            parsed = parse_size_value(value)
            if parsed:
                params[key] = f"{parsed[0]}x{parsed[1]}"


def run_nodes(
    db: Session,
    owner_id: int,
    board_id: int,
    node_ids: list[int],
) -> dict[str, Any]:
    """把选中的生成节点提交为一次平台批次。

    只做两件校验：工作流版本存在且 active、生成节点必须存在于本画布。
    参数校验完全交给既有 validate_task_params（submit_batch 内）。
    """
    board = _load_board(db, owner_id, board_id)
    nodes_by_id = {node.id: node for node in board.nodes}
    if not node_ids:
        raise ValidationError("未选择要运行的生成节点")
    unique_ids: list[int] = []
    seen: set[int] = set()
    for raw in node_ids:
        node_id = int(raw)
        if node_id in seen:
            continue
        seen.add(node_id)
        unique_ids.append(node_id)

    upstream_by_node = _collect_upstreams(db, board.id)
    rows: list[BatchRowIn] = []
    results: list[dict[str, Any]] = []
    for node_id in unique_ids:
        node = nodes_by_id.get(node_id)
        if not node:
            results.append({"node_id": node_id, "ok": False, "error": "节点不存在"})
            continue
        if node.kind != "generator":
            results.append({"node_id": node_id, "ok": False, "error": "只有生成节点可以运行"})
            continue
        payload = node.payload or {}
        version_id = int(payload.get("workflow_version_id") or 0)
        version = _workflow_version_active(db, version_id) if version_id else None
        if not version:
            results.append({"node_id": node_id, "ok": False, "error": "未选择有效的工作流（仅系统工作流库）"})
            continue
        params: dict[str, Any] = dict(payload.get("params") or {})
        schema = version.param_schema or []
        # 主提示词映射：payload.prompt → schema 里的 text/textarea 键（如 `text`/`prompt`）
        prompt_text = str(payload.get("prompt") or "").strip()
        if prompt_text:
            text_key = _prompt_text_key(schema) or "prompt"
            existing_text = params.get(text_key)
            if existing_text in (None, ""):
                params[text_key] = prompt_text
        # 非媒体参数默认值回填（连线注入之前，手填项不覆盖）
        _fill_param_defaults(db, params, schema)
        # 手填字符串值按 schema 转换（'0.9'→0.9、'1088x1920' 规范化），避免 validate 误报
        _coerce_param_values(params, schema)
        params.pop("source_refs", None)
        # 上游 content 资源注入（画布连线 → 工作流媒体参数）：
        # 按 param_schema 的媒体键（image/video/audio，media_order 排序）逐一填入，
        # 无媒体键则退回 source_refs 兜底；用户已手填的键不覆盖。
        upstream_ids = upstream_by_node.get(node_id) or []
        if upstream_ids:
            media_specs = sorted(
                (
                    spec
                    for spec in (version.param_schema or [])
                    if isinstance(spec, dict) and spec.get("type") in ("image", "video", "audio")
                ),
                key=lambda spec: (int(spec.get("media_order") or 0), str(spec.get("key") or "")),
            )
            used: set[int] = set()
            for spec in media_specs:
                key = str(spec.get("key") or "").strip()
                if not key:
                    continue
                existing = params.get(key)
                if existing not in (None, "", []):
                    continue
                want_kind = str(spec.get("type"))
                matched = [
                    rid
                    for rid in upstream_ids
                    if rid not in used and _resource_media_type(db, rid) == want_kind
                ]
                if not matched:
                    continue
                if spec.get("multiple"):
                    max_items = int(spec.get("max_items") or 0)
                    take = matched[:max_items] if max_items else matched
                    params[key] = take
                    used.update(take)
                else:
                    params[key] = matched[0]
                    used.add(matched[0])
        params[CANVAS_REF_KEY] = {"board_id": board.id, "node_id": node.id, "node_key": str(node.id)}
        rows.append(
            BatchRowIn(
                row_no=len(rows),
                generation_type_id=_workflow_type_id(db, version),
                workflow_version_id=version.id,
                params=params,
            )
        )
        results.append({"node_id": node_id, "ok": True})

    rows = [row for row in rows if row.params.get(CANVAS_REF_KEY)]
    skipped = [item for item in results if not item.get("ok")]
    if not rows:
        raise ValidationError("没有可运行的生成节点：" + ("；".join(str(item.get("error")) for item in skipped) or "未知原因"))

    batch = batch_service.create_batch(
        db,
        BatchCreateIn(
            name=f"画布 {board.title} · {len(rows)} 个生成节点",
            generation_type_id=rows[0].generation_type_id,
            workflow_version_id=rows[0].workflow_version_id,
            rows=rows,
        ),
        owner_id,
    )
    submit = batch_service.submit_batch(db, batch)
    db.refresh(batch)
    enqueued = int(submit.get("enqueued") or 0)
    invalid = int(submit.get("invalid") or 0)

    # 把校验结果写回生成节点（仅标记，不阻断其余节点）
    tasks = db.query(Task).filter(Task.batch_id == batch.id).order_by(Task.row_no).all()
    by_ref = {}
    for t in tasks:
        ref = (t.params or {}).get(CANVAS_REF_KEY) or {}
        by_ref[ref.get("node_id")] = t
    for node_id in unique_ids:
        node = nodes_by_id.get(node_id)
        if not node or node.kind != "generator":
            continue
        task = by_ref.get(node_id)
        payload = dict(node.payload or {})
        if task:
            payload["run"] = {
                "task_id": task.id,
                "batch_id": batch.id,
                "status": task.status,
                "error": task.error or (None if task.status != "DRAFT" else "参数校验未通过，未入队"),
            }
        node.payload = payload
        # run 响应同步带出 task_id / status：前端立即回填 payload.run（不等 WS），
        # 生成节点据此显示"排队中"并出现取消按钮（m05309-1/2）。
        entry = next((r for r in results if r.get("node_id") == node_id), None)
        if entry is not None and task:
            entry["task_id"] = task.id
            entry["status"] = task.status
            if task.error:
                entry["error"] = task.error
    board.lock_version = (board.lock_version or 0) + 1
    db.commit()

    return {
        "batch_id": batch.id,
        "submitted": enqueued,
        "invalid": invalid,
        "results": results,
        "lock_version": board.lock_version,
    }


def _collect_upstreams(db: Session, board_id: int) -> dict[int, list[int]]:
    """node_id → 连线上游 content 节点的 resource_id 列表。

    上游信息由前端在保存生成节点时合入 params（resource 型参数），
    这里再次推导一份，供产物回写与后续自动注入使用。
    """
    edges = db.query(FreeCanvasEdge).filter(FreeCanvasEdge.board_id == board_id).all()
    if not edges:
        return {}
    node_rows = (
        db.query(FreeCanvasNode)
        .filter(FreeCanvasNode.board_id == board_id, FreeCanvasNode.kind.in_(("content", "generator")))
        .all()
    )
    kind_by_id = {node.id: node.kind for node in node_rows}
    resource_by_node: dict[int, int | None] = {}
    for node in node_rows:
        if node.kind == "content":
            resource_by_node[node.id] = int((node.payload or {}).get("resource_id") or 0) or None
    upstream: dict[int, list[int]] = {}
    for edge in edges:
        if kind_by_id.get(edge.from_node_id) == "content" and kind_by_id.get(edge.to_node_id) == "generator":
            rid = resource_by_node.get(edge.from_node_id)
            if rid:
                upstream.setdefault(edge.to_node_id, []).append(rid)
    return upstream


def bind_upstream_resources(
    db: Session,
    board: FreeCanvasBoard,
    *,
    param_schema: list[dict] | None,
) -> None:
    """把生成节点连线上游的第一个 content 节点 resource 注入到 params（schema 中第一个媒体型参数 key）。"""
    upstream = _collect_upstreams(db, board.id)
    if not upstream:
        return
    media_keys: list[str] = []
    for spec in param_schema or []:
        if isinstance(spec, dict) and spec.get("type") in ("image", "video", "audio"):
            key = str(spec.get("key") or "").strip()
            if key:
                media_keys.append(key)
    for node in board.nodes:
        if node.kind != "generator":
            continue
        ids = upstream.get(node.id) or []
        if not ids:
            continue
        payload = dict(node.payload or {})
        params = dict(payload.get("params") or {})
        if media_keys:
            key = media_keys[0]
            params.setdefault(key, ids[0])
        else:
            params.setdefault("source_refs", ids)
        payload["params"] = params
        node.payload = payload


def listen_task_outputs() -> None:
    """进程内订阅 task 总线：canvas 任务完成 → 产物落 content 节点。

    在 app.lifespan 里调用一次；幂等（模块级标记）。
    """
    global _listener_attached
    if _listener_attached:
        return
    from app.core.events import bus

    bus.subscribe("task", _on_task_event)
    _listener_attached = True


_listener_attached = False


async def _on_task_event(payload: dict[str, Any]) -> None:
    event_type = str(payload.get("type") or "")
    if event_type not in ("completed", "failed"):
        return
    task_id = int(payload.get("task_id") or 0)
    if not task_id:
        return
    from app.db import SessionLocal

    db = SessionLocal()
    try:
        task = db.get(Task, task_id)
        if not task:
            return
        ref = (task.params or {}).get(CANVAS_REF_KEY)
        if not isinstance(ref, dict) or not ref.get("board_id") or not ref.get("node_id"):
            return
        if event_type == "failed":
            _mark_failed(db, task, str((payload.get("payload") or {}).get("error") or task.error or "任务失败"))
            db.commit()
            return
        # 用户在任务管理取消（task.cancel → CANCELLED，无 bus 事件）：下次画布加载时
        # 按任务真实状态覆盖节点 run.status（reconcile 每次取全量画布都会跑到的兜底）。
        elif task.status == "CANCELLED":
            _mark_failed(db, task, None)
            db.commit()
            return
        resource_ids = [row.resource_id for row in db.query(TaskResource.resource_id).filter(TaskResource.task_id == task_id, TaskResource.role == "output")]
        _write_outputs(db, task, ref, resource_ids)
        db.commit()
    except Exception:  # noqa: BLE001 — 回写失败绝不影响任务主链路
        db.rollback()
        logger.exception("free-canvas output writeback failed task=%s", task_id)
    finally:
        db.close()


def _mark_failed(db: Session, task: Task, message: str | None) -> None:
    node = _find_node(db, task)
    if not node:
        return
    payload = dict(node.payload or {})
    run = dict(payload.get("run") or {})
    run.update({
        "task_id": task.id,
        "batch_id": task.batch_id,
        "status": "CANCELLED" if message is None else "FAILED",
        "error": message,
    })
    payload["run"] = run
    node.payload = payload


def _find_node(db: Session, task: Task) -> FreeCanvasNode | None:
    ref = (task.params or {}).get(CANVAS_REF_KEY) or {}
    board_id, node_id = ref.get("board_id"), ref.get("node_id")
    if not board_id or not node_id:
        return None
    return (
        db.query(FreeCanvasNode)
        .filter(FreeCanvasNode.id == int(node_id), FreeCanvasNode.board_id == int(board_id))
        .first()
    )


def reconcile_canvas_outputs(db: Session, task: Task) -> bool:
    """任务在系统外被找回（任务管理"再检查"/重试等）后，把最终状态与产物回写画布节点。

    成功→复用 _write_outputs（更新 run 状态 + 落产物节点，幂等）；
    失败→_mark_failed。返回是否处理（无画布引用返回 False）。
    """
    ref = (task.params or {}).get(CANVAS_REF_KEY)
    if not isinstance(ref, dict) or not ref.get("board_id") or not ref.get("node_id"):
        return False
    if task.status == "SUCCESS":
        resource_ids = [
            row.resource_id
            for row in db.query(TaskResource.resource_id).filter(
                TaskResource.task_id == task.id, TaskResource.role == "output"
            )
        ]
        _write_outputs(db, task, ref, resource_ids)
    elif task.status == "FAILED":
        _mark_failed(db, task, str(task.error or "任务失败"))
    elif task.status == "CANCELLED":
        # 任务管理里被取消的任务：画布加载时把 run.status 对齐为 CANCELLED（否则节点永远显示"排队中"）。
        _mark_failed(db, task, None)
    else:
        return False
    return True


def _write_outputs(db: Session, task: Task, ref: dict[str, Any], resource_ids: list[int]) -> None:
    board = db.get(FreeCanvasBoard, int(ref["board_id"]))
    node = _find_node(db, task)
    if not board or not node:
        return
    payload = dict(node.payload or {})
    run = dict(payload.get("run") or {})
    run.update({"task_id": task.id, "batch_id": task.batch_id, "status": "SUCCESS", "error": None})
    payload["run"] = run
    node.payload = payload

    if not resource_ids:
        return
    existing = (
        db.query(FreeCanvasNode)
        .filter(
            FreeCanvasNode.board_id == board.id,
            FreeCanvasNode.kind == "content",
        )
        .all()
    )
    known_sources = {int((n.payload or {}).get("run_task_id") or 0) for n in existing}
    # 幂等：同一任务只落一次产物节点
    if task.id in known_sources:
        return
    # 幂等加固（m06814-1）：同画布内同一 resource 只保留一个产物节点——
    # 事件通道与"再检查"通道并发/反复触发时，按产物资源去重，保留最早节点。
    existing_rids = {
        int(rid)
        for n in existing
        if (rid := (n.payload or {}).get("resource_id")) is not None
    }
    resource_ids = [rid for rid in resource_ids if int(rid) not in existing_rids]
    if not resource_ids:
        return
    created: list[FreeCanvasNode] = []
    for rid in resource_ids:
        out = FreeCanvasNode(
            board_id=board.id,
            kind="content",
            pos_x=float(node.pos_x) + 280.0,
            pos_y=float(node.pos_y) + float(created.__len__()) * 180.0,
            width=220.0,
            height=180.0,
            payload={
                "source": "run_output",
                "resource_id": int(rid),
                "media_type": _resource_media_type(db, int(rid)) or "image",
                "label_ids": [],
                "title": (node.payload or {}).get("title") or "生成产物",
                "run_task_id": task.id,
            },
        )
        db.add(out)
        db.flush()
        created.append(out)
    for out in created:
        db.add(
            FreeCanvasEdge(
                board_id=board.id,
                from_node_id=node.id,
                to_node_id=out.id,
            )
        )
    board.lock_version = (board.lock_version or 0) + 1


# ---- 尾帧图（m05771-1）：视频 content 节点一键截取最后一帧为新图片资源 + 新 content 节点 ----

def extract_tail_frame(db: Session, owner_id: int, board_id: int, node_id: int) -> dict[str, Any]:
    """截取视频节点的尾帧（最后一帧）为图片资源并落一个新 content 节点。

    资源与节点幂等：同一视频只生成一次尾帧（Resource.meta.extract=tail_frame + source_video）。
    """
    import io
    import os
    import subprocess
    from datetime import datetime, timezone

    from app.services.resource_service import _sha256, thumbnail_storage_key
    from app.storage.local_fs import get_storage

    board = _load_board(db, owner_id, board_id)
    node = next((n for n in board.nodes if n.id == int(node_id)), None)
    if not node:
        raise BoardNotFoundError("节点不存在")
    if node.kind != "content":
        raise ValidationError("只有内容节点可以截取尾帧")
    payload = node.payload or {}
    if str(payload.get("media_type") or "") != "video":
        raise ValidationError("只有视频节点可以截取尾帧")
    resource_id = int(payload.get("resource_id") or 0)
    video = db.get(Resource, resource_id)
    if not video or video.deleted_at is not None:
        raise ValidationError("视频资源不存在")

    # 幂等：该视频已有尾帧资源 → 直接复用（节点已存在则返回它）
    # meta.source_video 写入为 int，sqlite/MySQL 的 JSON 文本比较需 CAST 成 TEXT
    from sqlalchemy import cast as sa_cast, String as sa_String

    existing_res = (
        db.query(Resource)
        .filter(
            Resource.meta["extract"].as_string() == "tail_frame",
            sa_cast(Resource.meta["source_video"].as_string(), sa_String) == str(video.id),
        )
        .first()
    )
    if existing_res:
        existing_node = (
            db.query(FreeCanvasNode)
            .filter(
                FreeCanvasNode.board_id == board.id,
                FreeCanvasNode.kind == "content",
            )
            .all()
        )
        for n in existing_node:
            if n.payload and int((n.payload or {}).get("resource_id") or 0) == int(existing_res.id):
                return {"node": node_out(db, n), "resource_id": int(existing_res.id), "created": False}

    storage = get_storage()
    if not storage.exists(video.storage_key):
        raise ValidationError("视频文件不存在")
    src_path = storage.abs_path(video.storage_key)

    # 末帧抽取（实测：-ss 越界出 0 字节；-sseof 逆序 seek 安全，-0.35s 覆盖末 GOP 至最后 1 帧）
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-sseof", "-0.35", "-i", src_path, "-frames:v", "1",
         "-q:v", "2", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
        capture_output=True, timeout=60,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise ValidationError("尾帧抽取失败（ffmpeg 无输出）")
    data = proc.stdout

    sha = _sha256(data)
    stem = os.path.splitext(os.path.basename(video.filename or f"video_{video.id}"))[0][:180]
    filename = f"{stem}_tail.jpg"
    key = f"resources/{datetime.now(timezone.utc):%Y-%m}/{sha[:16]}/{filename}"
    thumb_key = thumbnail_storage_key(key)
    saved_keys: list[str] = []
    try:
        storage.save_bytes(data, key)
        saved_keys.append(key)
        from app.services.resource_service import build_image_thumbnail

        thumb_data, thumb_w, thumb_h = build_image_thumbnail(data)
        storage.save_bytes(thumb_data, thumb_key)
        saved_keys.append(thumb_key)
        # 实际像素尺寸：用 PIL 读（JPEG 头解析，失败则用缩略图尺寸兜底）
        width = height = None
        try:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as im:
                width, height = im.size
        except Exception:  # noqa: BLE001
            width, height = thumb_w, thumb_h
        tail = Resource(
            owner_id=video.owner_id,
            folder_id=video.folder_id,
            media_type="image",
            direction="output",
            filename=filename,
            mime="image/jpeg",
            size=len(data),
            sha256=sha,
            storage_key=key,
            thumb_key=thumb_key,
            width=width,
            height=height,
            visibility=video.visibility,
            meta={"source_video": video.id, "extract": "tail_frame"},
        )
        db.add(tail)
        db.flush()

        tail_node = FreeCanvasNode(
            board_id=board.id,
            kind="content",
            pos_x=float(node.pos_x) + 28.0,
            pos_y=float(node.pos_y) + 196.0,
            width=220.0,
            height=180.0,
            payload={
                "source": "run_output",
                "resource_id": int(tail.id),
                "media_type": "image",
                "label_ids": [],
                "title": f"尾帧 · {stem}",
                "tail_of": int(video.id),
            },
        )
        db.add(tail_node)
        db.flush()
        board.lock_version = (board.lock_version or 0) + 1
        db.commit()
        db.refresh(tail_node)
        return {"node": node_out(db, tail_node), "resource_id": int(tail.id), "created": True}
    except Exception:
        db.rollback()
        for saved_key in saved_keys:
            try:
                storage.delete(saved_key)
            except Exception:  # noqa: BLE001
                pass
        raise


def node_out(db: Session, node: FreeCanvasNode) -> dict[str, Any]:
    from app.short_drama.free_canvas_service import node_out as svc_node_out

    return svc_node_out(node)
