"""V5 自由画布 Run 服务（RFC §13.2）：生成节点 → 平台批次 → 产物回写 content 节点。"""
from __future__ import annotations

import logging
from typing import Any, Callable, NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Batch,
    GenerationType,
    FreeCanvasBoard,
    FreeCanvasEdge,
    FreeCanvasNode,
    Resource,
    Task,
    TaskResource,
    TaskEvent,
    Workflow,
    WorkflowVersion,
)
from app.schemas.schemas import BatchCreateIn, BatchRowIn
from app.services import batch_service
from app.short_drama.free_canvas_service import (
    BoardNotFoundError,
    BoardConflictError,
    ValidationError,
    _load_board,
    lock_board_for_write,
    edge_out,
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
    *, lock_version: int | None = None,
) -> dict[str, Any]:
    """把选中的生成节点提交为一次平台批次。

    只做两件校验：工作流版本存在且 active、生成节点必须存在于本画布。
    参数校验完全交给既有 validate_task_params（submit_batch 内）。
    """
    lock_board_for_write(db, board_id)
    board = _load_board(db, owner_id, board_id)
    if lock_version is not None and lock_version != board.lock_version:
        raise BoardConflictError("画布已更新，请同步后运行")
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

    upstream_by_node = _collect_upstreams(db, board)
    frame_cache: dict[tuple[int, str, int | None], int] = {}
    tail_saved_keys: list[str] = []

    rows: list[BatchRowIn] = []
    results: list[dict[str, Any]] = []
    try:
        for node_id in unique_ids:
            node = nodes_by_id.get(node_id)
            if not node:
                results.append({"node_id": node_id, "ok": False, "error": "节点不存在"})
                continue
            if node.kind != "generator":
                results.append({"node_id": node_id, "ok": False, "error": "只有生成节点可以运行"})
                continue
            payload = node.payload or {}
            if payload.get("take_locked") is True:
                results.append({"node_id": node_id, "ok": False, "error": "选片已锁定，请先解锁再生成"})
                continue
            if payload.get("execution_provider") == "gemini_image":
                from app.models.ai import ImageProviderConfig
                from app.services.generation_type_service import get_select_options

                options = payload.get("gemini")
                pid = options.get("provider_id") if isinstance(options, dict) else None
                provider = db.get(ImageProviderConfig, pid) if type(pid) is int and 0 < pid < 2**31 else None
                kind = db.query(GenerationType).filter_by(code="mixed", enabled=True, deleted_at=None).first()
                wires = upstream_by_node.get(node_id, [])
                prompt = str(payload.get("prompt") or "").strip()
                prompt_assist = payload.get("prompt_assist") if isinstance(payload.get("prompt_assist"), dict) and payload.get("prompt_assist", {}).get("enabled") else None
                size = options.get("size") if isinstance(options, dict) else None
                error = None
                if not provider or not provider.enabled or not kind:
                    error = "请选择可用的 Gemini Image 服务商并启用混合生图"
                elif not prompt and not (prompt_assist and wires and prompt_assist.get("use_images", True) is not False):
                    error = "请填写图片提示词"
                elif size and size not in [o.get("value") for o in get_select_options(db, "image_size") if isinstance(o, dict)]:
                    error = "请重新选择图片尺寸"
                elif any(w.media_type != "image" or db.get(Resource, w.resource_id).owner_id != owner_id for w in wires):
                    error = "Gemini Image 仅接受自己的图片素材"
                if error:
                    results.append({"node_id": node_id, "ok": False, "error": error})
                    continue
                params = {
                    "__execution_provider": "gemini_image", "__provider_config_id": pid,
                    "prompt": prompt, "size": size or None,
                    "reference_resource_ids": [w.resource_id for w in wires],
                    CANVAS_REF_KEY: {"board_id": board.id, "node_id": node.id,
                                     "node_key": str(node.id), "client_id": payload.get("canvas_client_id")},
                }
                if prompt_assist:
                    params["__prompt_assist"] = {**prompt_assist, "mode": "gemini_image", "prompt_key": "prompt"}
                rows.append(BatchRowIn(row_no=len(rows), generation_type_id=kind.id, params=params))
                results.append({"node_id": node_id, "ok": True})
                continue
            if payload.get("execution_provider") == "tela":
                from app.services.tela_service import MODES, SWAPS, check_inputs, generation_params, TelaError

                wires = list(upstream_by_node.get(node_id, []))
                options = payload.get("tela") or {}
                try:
                    if not isinstance(options, dict) or not options.get("station"):
                        raise TelaError("请选择 Tela 工作站")
                    mode = str(options.get("mode", "i2v"))
                    if mode not in MODES:
                        raise TelaError("请选择有效的 Tela 模式")
                    kind = db.query(GenerationType).filter_by(code=mode, enabled=True, deleted_at=None).first()
                    if not kind:
                        raise TelaError("请启用" + MODES[mode])
                    if mode in SWAPS:
                        wires.sort(key=lambda w: w.media_type != "video")
                    if mode in ("start_end", "image_inpaint", "video_inpaint") and options.get("reverse") is True:
                        wires[:2] = wires[1::-1]
                    check_inputs(mode, [w.media_type for w in wires])
                    if mode == "multiref":
                        wires.sort(key=lambda w: ("image", "video", "audio").index(w.media_type))
                    count = options.get("candidates", 1)
                    if type(count) is not int or not 1 <= count <= 8:
                        raise TelaError("候选数量应为 1 至 8")
                    prompt_assist = payload.get("prompt_assist") if isinstance(payload.get("prompt_assist"), dict) and payload.get("prompt_assist", {}).get("enabled") else None
                    gen_input = {**options, "prompt": payload.get("prompt")}
                    if prompt_assist:
                        gen_input["__prompt_assist"] = {**prompt_assist, "mode": mode, "prompt_key": "prompt"}
                    params = generation_params(gen_input)
                except TelaError as exc:
                    results.append({"node_id": node_id, "ok": False, "error": str(exc)})
                    continue
                params.update({
                    "__execution_provider": "tela", "__provider_config_id": options["station"],
                    "mode": mode, "media_ids": [w.resource_id for w in wires],
                    CANVAS_REF_KEY: {"board_id": board.id, "node_id": node.id,
                                     "node_key": str(node.id), "client_id": payload.get("canvas_client_id")},
                })
                if prompt_assist:
                    params["__prompt_assist"] = {**prompt_assist, "mode": mode, "prompt_key": "prompt"}
                for index in range(count):
                    candidate = params.copy()
                    if count > 1:
                        candidate["__candidate_index"] = index
                        if params["seed"] != -1:
                            candidate["seed"] = (params["seed"] + index) % (2**31)
                    rows.append(BatchRowIn(row_no=len(rows), generation_type_id=kind.id, params=candidate))
                results.append({"node_id": node_id, "ok": True})
                continue
            version_id = int(payload.get("workflow_version_id") or 0)
            version = _workflow_version_active(db, version_id) if version_id else None
            if not version:
                results.append({"node_id": node_id, "ok": False, "error": "未选择有效的工作流（仅系统工作流库）"})
                continue
            params: dict[str, Any] = dict(payload.get("params") or {})
            schema = version.param_schema or []
            frame_overrides = (
                payload.get("video_frame_overrides")
                if isinstance(payload.get("video_frame_overrides"), dict)
                else {}
            )

            def _resolve_video_frame(
                slot_port: str,
                wire_port: str,
                video_rid: int,
                _overrides: dict[str, Any] = frame_overrides,
            ) -> int:
                cfg = _overrides.get(f"{slot_port}:{video_rid}")
                if not isinstance(cfg, dict):
                    cfg = _overrides.get(f"{wire_port}:{video_rid}")
                if not isinstance(cfg, dict):
                    cfg = {}
                mode = str(cfg.get("mode") or "tail").strip()
                if mode not in ("tail", "first", "time"):
                    mode = "tail"
                raw_ms = cfg.get("time_ms")
                t_ms = max(0, int(raw_ms)) if (mode == "time" and raw_ms is not None) else None
                if mode == "time" and (t_ms is None or t_ms == 0):
                    mode = "first"
                    t_ms = None
                cache_key = (int(video_rid), mode, t_ms)
                if cache_key in frame_cache:
                    return frame_cache[cache_key]
                video = db.get(Resource, int(video_rid))
                if not video or video.deleted_at is not None or video.media_type != "video":
                    raise ValidationError("视频资源不存在")
                res = _ensure_edge_frame_resource(
                    db,
                    video,
                    mode,
                    time_ms=t_ms,
                    saved_keys=tail_saved_keys,
                )
                frame_cache[cache_key] = int(res.id)
                return int(res.id)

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
            try:
                _apply_media_inputs(
                    params,
                    version.id,
                    schema,
                    upstream_by_node.get(node_id, []),
                    resolve_video_frame=_resolve_video_frame,
                )
            except ValidationError as exc:
                results.append({"node_id": node_id, "ok": False, "error": str(exc)})
                continue
            params[CANVAS_REF_KEY] = {"board_id": board.id, "node_id": node.id, "node_key": str(node.id)}
            if payload.get("canvas_client_id"):
                params[CANVAS_REF_KEY]["client_id"] = payload["canvas_client_id"]
            prompt_assist = payload.get("prompt_assist") if isinstance(payload.get("prompt_assist"), dict) and payload.get("prompt_assist", {}).get("enabled") else None
            if prompt_assist:
                params["__prompt_assist"] = {
                    **prompt_assist,
                    "prompt_key": _prompt_text_key(schema) or "prompt",
                }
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
    except Exception:
        if tail_saved_keys:
            from app.storage.local_fs import get_storage

            storage = get_storage()
            for key in tail_saved_keys:
                try:
                    storage.delete(key)
                except Exception:  # noqa: BLE001
                    pass
        raise

    batch = batch_service.create_batch(
        db,
        BatchCreateIn(
            name=f"画布 {board.title} · {len(rows)} 个生成节点",
            generation_type_id=rows[0].generation_type_id,
            workflow_version_id=rows[0].workflow_version_id,
            rows=rows,
        ),
        owner_id,
        commit=False,
    )
    submit = batch_service.submit_batch(db, batch, commit=False)
    db.flush()
    enqueued = int(submit.get("enqueued") or 0)
    invalid = int(submit.get("invalid") or 0)

    # 把校验结果写回生成节点（仅标记，不阻断其余节点）
    tasks = db.query(Task).filter(Task.batch_id == batch.id).order_by(Task.row_no).all()
    by_ref = {}
    for t in tasks:
        ref = (t.params or {}).get(CANVAS_REF_KEY) or {}
        by_ref.setdefault(ref.get("node_id"), []).append(t)
    for node_id in unique_ids:
        node = nodes_by_id.get(node_id)
        if not node or node.kind != "generator":
            continue
        group = by_ref.get(node_id, [])
        task = group[-1] if group else None
        payload = dict(node.payload or {})
        if task:
            payload["run"] = {
                "task_id": task.id,
                **({"candidate_task_ids": [t.id for t in group]} if len(group) > 1 else {}),
                "batch_id": batch.id,
                "status": task.status,
                "error": task.error or (None if task.status != "DRAFT" else "参数校验未通过，未入队"),
            }
        node.payload = payload
        # run 响应同步带出 task_id / status：前端立即回填 payload.run（不等 WS），
        # 生成节点据此显示"排队中"并出现取消按钮（m05309-1/2）。
        entry = next((r for r in results if r.get("node_id") == node_id), None)
        if entry is not None and task:
            entry["run"] = dict(payload["run"])
            entry["task_id"] = task.id
            entry["status"] = task.status
            if task.error:
                entry["error"] = task.error
    base_version = board.lock_version or 0
    board.lock_version = base_version + 1
    db.commit()

    return {
        "base_version": base_version,
        "batch_id": batch.id,
        "submitted": enqueued,
        "invalid": invalid,
        "results": results,
        "lock_version": base_version + 1,
    }


class MediaInput(NamedTuple):
    port: str
    resource_id: int
    media_type: str | None


def _collect_upstreams(db: Session, board: FreeCanvasBoard) -> dict[int, list[MediaInput]]:
    """Read the saved edge order and the actual type of each connected resource."""
    sources = {n.id: int((n.payload or {}).get("resource_id") or 0) for n in board.nodes if n.kind == "content"}
    edges = sorted((e for e in board.edges if e.from_node_id in sources), key=lambda e: e.id)
    ids = {sources[e.from_node_id] for e in edges}
    if not ids:
        return {}
    kinds = dict(db.execute(select(Resource.id, Resource.media_type).where(
        Resource.id.in_(ids), Resource.deleted_at.is_(None),
    )).all())
    upstream: dict[int, list[MediaInput]] = {}
    for edge in edges:
        rid = sources[edge.from_node_id]
        upstream.setdefault(edge.to_node_id, []).append(MediaInput(edge.to_port or "in", rid, kinds.get(rid)))
    return upstream


def _apply_media_inputs(
    params: dict[str, Any],
    version_id: int,
    schema: list[dict],
    wires: list[MediaInput],
    *,
    resolve_video_frame: Callable[[str, str, int], int] | None = None,
) -> None:
    """Explicit bindings win. Legacy generic edges fill remaining unset slots; videos wired to image slots default to tail frames (configurable to first/timestamp)."""
    slots = {f"wf:{version_id}:{i}": spec for i, spec in enumerate(schema)
             if isinstance(spec, dict) and spec.get("key") and spec.get("type") in ("image", "video", "audio")}
    generic: list[MediaInput] = []
    named: dict[str, list[int]] = {}
    used: set[int] = set()

    def _bind_resource(slot_port: str, wire: MediaInput, target_type: str) -> int:
        if target_type == "image" and wire.media_type == "video":
            return resolve_video_frame(slot_port, wire.port, wire.resource_id) if resolve_video_frame else wire.resource_id
        return wire.resource_id

    for wire in wires:
        if not wire.port.startswith("wf:"):
            generic.append(wire)
            continue
        spec = slots.get(wire.port)
        if spec is None:
            raise ValidationError("连线指向旧工作流输入，请重新连接素材")
        label = spec.get("label") or spec["key"]
        video_to_image = spec["type"] == "image" and wire.media_type == "video"
        if wire.media_type != spec["type"] and not video_to_image:
            raise ValidationError(f"输入“{label}”的素材不存在或类型不符")
        values = named.setdefault(wire.port, [])
        used.add(wire.resource_id)
        values.append(_bind_resource(wire.port, wire, spec["type"]))
        limit = int(spec.get("max_items") or 0) if spec.get("multiple") else 1
        if limit and len(values) > limit:
            raise ValidationError(f"输入“{label}”最多接入 {limit} 个素材")
    for port, values in named.items():
        spec = slots[port]
        params[spec["key"]] = values if spec.get("multiple") else values[0]
    for slot_port, spec in sorted(slots.items(), key=lambda kv: (int(kv[1].get("media_order") or 0), str(kv[1]["key"]))):
        key = spec["key"]
        if params.get(key) not in (None, "", []):
            continue
        exact = [w for w in generic if w.resource_id not in used and w.media_type == spec["type"]]
        fallback = (
            [w for w in generic if w.resource_id not in used and w.media_type == "video"]
            if spec["type"] == "image"
            else []
        )
        matched = exact + fallback
        if matched:
            limit = int(spec.get("max_items") or 0) if spec.get("multiple") else 1
            chosen = matched[:limit] if limit else matched
            used.update(w.resource_id for w in chosen)
            bound = [_bind_resource(slot_port, w, spec["type"]) for w in chosen]
            params[key] = bound if spec.get("multiple") else bound[0]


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


def _handle_task_event_sync(task_id: int, event_type: str, payload: dict[str, Any]) -> tuple[int | None, dict[str, Any] | None]:
    from app.db import SessionLocal

    db = SessionLocal()
    try:
        task = db.get(Task, task_id)
        if not task:
            return None, None
        ref = (task.params or {}).get(CANVAS_REF_KEY)
        if not isinstance(ref, dict) or not ref.get("board_id") or not ref.get("node_id"):
            return None, None
        receipt = None
        if task.status == "CANCELLED":
            _mark_failed(db, task, None)
        elif event_type == "failed":
            _mark_failed(db, task, str((payload.get("payload") or {}).get("error") or task.error or "任务失败"))
        else:
            receipt = apply_completed_outputs(db, task)
        owner_id = task.user_id
        db.commit()
        return owner_id, receipt
    except Exception:  # noqa: BLE001 — 回写失败绝不影响任务主链路
        db.rollback()
        logger.exception("free-canvas output writeback failed task=%s", task_id)
        return None, None
    finally:
        db.close()


async def _on_task_event(payload: dict[str, Any]) -> None:
    import asyncio

    event_type = str(payload.get("type") or "")
    if event_type not in ("completed", "failed"):
        return
    task_id = int(payload.get("task_id") or 0)
    if not task_id:
        return
    owner_id, receipt = await asyncio.to_thread(_handle_task_event_sync, task_id, event_type, payload)
    if owner_id is not None and receipt is not None:
        await publish_output_receipt(owner_id, receipt)


def _mark_failed(db: Session, task: Task, message: str | None) -> None:
    ref = (task.params or {}).get(CANVAS_REF_KEY) or {}
    if not ref.get("board_id"):
        return
    lock_board_for_write(db, int(ref["board_id"]))
    node = _find_node(db, task)
    if not node or (ref.get("client_id") and ref["client_id"] != (node.payload or {}).get("canvas_client_id")):
        return
    payload = dict(node.payload or {})
    run = dict(payload.get("run") or {})
    if int(run.get("task_id") or 0) > task.id:
        return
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


async def publish_output_receipt(owner_id: int | None, receipt: dict[str, Any] | None) -> None:
    """Publish only after the corresponding nodes and edges are committed."""
    if owner_id is not None and receipt:
        from app.core.events import publish_task_event
        await publish_task_event(receipt["task_id"], "canvas_outputs", 100, receipt, owner_id=owner_id)


def apply_completed_outputs(db: Session, task: Task) -> dict[str, Any] | None:
    ref = (task.params or {}).get(CANVAS_REF_KEY)
    if not isinstance(ref, dict) or not ref.get("board_id") or not ref.get("node_id"):
        return None
    board_id = int(ref["board_id"])
    lock_board_for_write(db, board_id)
    board = db.get(FreeCanvasBoard, board_id, populate_existing=True)
    node = _find_node(db, task)
    if not board or not node or node.kind != "generator":
        return None
    if ref.get("client_id") and ref["client_id"] != (node.payload or {}).get("canvas_client_id"):
        return None
    if node.deleted_at is not None:
        pending = node.deferred_output_task_ids or []
        if task.id not in pending:
            node.deferred_output_task_ids = [*pending, task.id]
        return None
    base_version = board.lock_version
    payload = dict(node.payload or {})
    run = {"task_id": task.id, "batch_id": task.batch_id, "status": "SUCCESS", "error": None}
    current_run = payload.get("run") or {}
    changed = int(current_run.get("task_id") or 0) <= task.id and current_run != run
    if changed:
        node.payload = {**payload, "run": run}

    # A durable receipt distinguishes a replay from an output intentionally removed by the user.
    log = db.scalar(select(TaskEvent).where(TaskEvent.task_id == task.id, TaskEvent.type == "canvas_outputs"))
    recorded = dict(log.payload.get("outputs", {}) if log else {})
    resource_ids = db.scalars(select(TaskResource.resource_id).where(
        TaskResource.task_id == task.id, TaskResource.role == "output"
    ).order_by(TaskResource.id)).all()
    nodes_by_id = {n.id: n for n in board.nodes}
    edges_by_id = {e.id: e for e in board.edges}
    existing_outputs = {
        n.payload.get("resource_id"): n for n in board.nodes
        if n.kind == "content" and (n.payload or {}).get("run_task_id")
    }
    for rid in dict.fromkeys(resource_ids):
        if str(rid) in recorded:
            continue
        out = existing_outputs.get(rid)
        if out is None:
            index = (task.params or {}).get("__candidate_index")
            multiple = type(index) is int and 0 <= index < 8
            x = node.pos_x + (max(420, int(node.width or 0) + 50))
            y = node.pos_y + (index * 420 if multiple else len(recorded) * 180)
            # Retain older takes when another batch finishes at the same location.
            if (task.params or {}).get("__execution_provider") in ("tela", "gemini_image") or payload.get("shot_group"):
                while any(abs(other.pos_x - x) < 260 and abs(other.pos_y - y) < 400
                          for other in nodes_by_id.values()):
                    y += 420
            out = FreeCanvasNode(
                board_id=board.id, kind="content",
                pos_x=x, pos_y=y,
                width=220, height=180, payload={
                    "source": "run_output", "resource_id": rid,
                    "media_type": _resource_media_type(db, rid) or "image",
                    "title": f"候选 {index + 1}" if multiple else payload.get("title") or "生成产物", "run_task_id": task.id,
                },
            )
            db.add(out)
            db.flush()
            nodes_by_id[out.id] = out
            changed = True
        edge = next((e for e in edges_by_id.values() if e.from_node_id == node.id and e.to_node_id == out.id), None)
        if edge is None:
            edge = FreeCanvasEdge(board_id=board.id, from_node_id=node.id, to_node_id=out.id)
            db.add(edge)
            db.flush()
            edges_by_id[edge.id] = edge
            changed = True
        recorded[str(rid)] = [out.id, edge.id]

    if log is None:
        db.add(TaskEvent(task_id=task.id, type="canvas_outputs", progress=100, payload={"outputs": recorded}))
    elif recorded != log.payload.get("outputs"):
        log.payload = {"outputs": recorded}
    if changed:
        board.lock_version = base_version + 1
    # SQLite may recycle a deleted row ID. Check the resource and both endpoints on replay.
    outputs = []
    output_edges = []
    for resource_key, (nid, eid) in recorded.items():
        out = nodes_by_id.get(nid)
        if not out or out.kind != "content" or (out.payload or {}).get("resource_id") != int(resource_key):
            continue
        outputs.append(node_out(db, out))
        edge = edges_by_id.get(eid)
        if edge and edge.from_node_id == node.id and edge.to_node_id == out.id:
            output_edges.append(edge_out(edge))
    return {
        "board_id": board.id, "node_id": node.id, "task_id": task.id, "run": node.payload.get("run"),
        "base_version": base_version, "lock_version": board.lock_version,
        "nodes": outputs, "edges": output_edges,
    }


# ---- 首帧/尾帧图（m05771-1）：视频 content 节点一键截取首帧或最后一帧为新图片资源 + 新 content 节点 ----

def _ensure_edge_frame_resource(
    db: Session,
    video: Resource,
    edge: str,
    *,
    time_ms: int | None = None,
    saved_keys: list[str] | None = None,
) -> Resource:
    """抽取并持久化视频首帧/尾帧/指定时间帧图片 Resource（同视频同模式幂等复用）。"""
    import io
    import os
    import subprocess
    from datetime import datetime, timezone

    from sqlalchemy import String as sa_String, cast as sa_cast

    from app.services.resource_service import _sha256, build_image_thumbnail, thumbnail_storage_key
    from app.storage.local_fs import get_storage

    if edge == "time" and time_ms is not None:
        t_ms = max(0, int(time_ms))
        label = f"{t_ms / 1000.0:.2f}s 帧"
        extract_tag = f"time_{t_ms}"
        suffix = f"_f{t_ms}.jpg"
    elif edge == "first":
        t_ms = None
        label = "首帧"
        extract_tag = "first_frame"
        suffix = "_first.jpg"
    else:
        t_ms = None
        label = "尾帧"
        extract_tag = "tail_frame"
        suffix = "_tail.jpg"

    storage = get_storage()
    existing_res = (
        db.query(Resource)
        .filter(
            Resource.deleted_at.is_(None),
            Resource.meta["extract"].as_string() == extract_tag,
            sa_cast(Resource.meta["source_video"].as_string(), sa_String) == str(video.id),
        )
        .first()
    )
    if existing_res and storage.exists(existing_res.storage_key):
        return existing_res

    if not storage.exists(video.storage_key):
        raise ValidationError("视频文件不存在")
    src_path = storage.abs_path(video.storage_key)

    if edge == "time" and t_ms is not None:
        ffmpeg_cmd = [
            "ffmpeg", "-v", "error", "-ss", f"{t_ms / 1000.0:.3f}", "-i", src_path,
            "-frames:v", "1", "-q:v", "2", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ]
    elif edge == "first":
        ffmpeg_cmd = [
            "ffmpeg", "-v", "error", "-i", src_path, "-frames:v", "1",
            "-q:v", "2", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ]
    else:
        ffmpeg_cmd = [
            "ffmpeg", "-v", "error", "-sseof", "-0.35", "-i", src_path, "-frames:v", "1",
            "-q:v", "2", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ]
    proc = subprocess.run(ffmpeg_cmd, capture_output=True, timeout=60)
    if (proc.returncode != 0 or not proc.stdout) and edge == "time":
        # 若指定时间戳越界接近结尾导致无帧，兜底回退到尾帧
        fallback_cmd = [
            "ffmpeg", "-v", "error", "-sseof", "-0.35", "-i", src_path, "-frames:v", "1",
            "-q:v", "2", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ]
        proc = subprocess.run(fallback_cmd, capture_output=True, timeout=60)
    if proc.returncode != 0 or not proc.stdout:
        raise ValidationError(f"{label}抽取失败（ffmpeg 无输出）")
    data = proc.stdout

    sha = _sha256(data)
    stem = os.path.splitext(os.path.basename(video.filename or f"video_{video.id}"))[0][:180]
    filename = f"{stem}{suffix}"
    key = f"resources/{datetime.now(timezone.utc):%Y-%m}/{sha[:16]}/{filename}"
    thumb_key = thumbnail_storage_key(key)

    storage.save_bytes(data, key)
    if saved_keys is not None:
        saved_keys.append(key)
    thumb_data, thumb_w, thumb_h = build_image_thumbnail(data)
    storage.save_bytes(thumb_data, thumb_key)
    if saved_keys is not None:
        saved_keys.append(thumb_key)

    width = height = None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            width, height = im.size
    except Exception:  # noqa: BLE001
        width, height = thumb_w, thumb_h

    frame_meta: dict[str, Any] = {"source_video": video.id, "extract": extract_tag}
    if t_ms is not None:
        frame_meta["time_ms"] = t_ms
    frame_res = Resource(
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
        meta=frame_meta,
    )
    db.add(frame_res)
    db.flush()
    return frame_res


def _extract_edge_frame(db: Session, owner_id: int, board_id: int, node_id: int, edge: str) -> dict[str, Any]:
    """截取视频节点的首帧（first）或尾帧（tail）为图片资源并落一个新 content 节点。

    资源与节点幂等：同一视频同方向只生成一次（Resource.meta.extract + source_video）。
    """
    import os

    from app.storage.local_fs import get_storage

    is_first = edge == "first"
    label = "首帧" if is_first else "尾帧"
    payload_ref_key = "first_of" if is_first else "tail_of"
    pos_x_offset = -210.0 if is_first else 28.0

    board = _load_board(db, owner_id, board_id)
    node = next((n for n in board.nodes if n.id == int(node_id)), None)
    if not node:
        raise BoardNotFoundError("节点不存在")
    if node.kind != "content":
        raise ValidationError(f"只有内容节点可以截取{label}")
    payload = node.payload or {}
    if str(payload.get("media_type") or "") != "video":
        raise ValidationError(f"只有视频节点可以截取{label}")
    resource_id = int(payload.get("resource_id") or 0)
    video = db.get(Resource, resource_id)
    if not video or video.deleted_at is not None:
        raise ValidationError("视频资源不存在")

    storage = get_storage()
    saved_keys: list[str] = []
    try:
        # 先无锁检查是否已有同方向帧节点，避免无谓执行 ffmpeg。
        for candidate in board.nodes:
            if candidate.kind == "content" and (candidate.payload or {}).get(payload_ref_key) == video.id:
                base_version = board.lock_version
                return {"node": node_out(db, candidate), "resource_id": candidate.payload["resource_id"],
                        "created": False, "base_version": base_version, "lock_version": base_version}

        # 耗时的 ffmpeg 抽帧与缩略图生成在获取画布行锁之前完成，避免持锁长达 60s 阻塞画布写操作。
        frame_res = _ensure_edge_frame_resource(db, video, edge, saved_keys=saved_keys)

        lock_board_for_write(db, board_id)
        db.refresh(board)
        db.refresh(node)
        if node.deleted_at is not None:
            raise BoardNotFoundError("节点不存在")
        base_version = board.lock_version
        active_content_nodes = (
            db.query(FreeCanvasNode)
            .filter(
                FreeCanvasNode.board_id == board.id,
                FreeCanvasNode.kind == "content",
                FreeCanvasNode.deleted_at.is_(None),
            )
            .all()
        )
        for candidate in active_content_nodes:
            cand_payload = candidate.payload or {}
            if (
                cand_payload.get(payload_ref_key) == video.id
                or int(cand_payload.get("resource_id") or 0) == int(frame_res.id)
            ):
                db.commit()
                return {
                    "node": node_out(db, candidate),
                    "resource_id": int(cand_payload.get("resource_id") or frame_res.id),
                    "created": False,
                    "base_version": base_version,
                    "lock_version": base_version,
                }

        stem = os.path.splitext(os.path.basename(video.filename or f"video_{video.id}"))[0][:180]
        frame_node = FreeCanvasNode(
            board_id=board.id,
            kind="content",
            pos_x=float(node.pos_x) + pos_x_offset,
            pos_y=float(node.pos_y) + 196.0,
            width=220.0,
            height=180.0,
            payload={
                "source": "run_output",
                "resource_id": int(frame_res.id),
                "media_type": "image",
                "label_ids": [],
                "title": f"{label} · {stem}",
                payload_ref_key: int(video.id),
            },
        )
        db.add(frame_node)
        db.flush()
        board.lock_version = (board.lock_version or 0) + 1
        db.commit()
        db.refresh(frame_node)
        return {"node": node_out(db, frame_node), "resource_id": int(frame_res.id), "created": True,
                "base_version": base_version, "lock_version": base_version + 1}
    except Exception:
        db.rollback()
        for saved_key in saved_keys:
            try:
                storage.delete(saved_key)
            except Exception:  # noqa: BLE001
                pass
        raise


def extract_first_frame(db: Session, owner_id: int, board_id: int, node_id: int) -> dict[str, Any]:
    """截取视频节点的首帧（第一帧）为图片资源并落一个新 content 节点。"""
    return _extract_edge_frame(db, owner_id, board_id, node_id, "first")


def extract_tail_frame(db: Session, owner_id: int, board_id: int, node_id: int) -> dict[str, Any]:
    """截取视频节点的尾帧（最后一帧）为图片资源并落一个新 content 节点。"""
    return _extract_edge_frame(db, owner_id, board_id, node_id, "tail")


def node_out(db: Session, node: FreeCanvasNode) -> dict[str, Any]:
    from app.short_drama.free_canvas_service import node_out as svc_node_out

    return svc_node_out(node)
