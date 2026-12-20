"""AI 助手 L1 生成提案工具（docs/v4 §5.5 draft_generation 契约）。

- draft_generation 只做「校验与规范化」，不创建任何任务；
  返回 missing/规范化参数/执行路径，模型据此向用户出确认卡。
- ComfyUI 路径：解析生成类型 → 默认工作流版本（或显式
  workflow_version_id）→ validate_task_params 得到 clean + errors；
- gemini_image 路径：仅 generation_type.code == "mixed" 且有启用的
  ImageProviderConfig（gallery.py provider_inputs 先例）；
  参数收敛为 prompt/reference_resource_ids/size + __provider 保留键。
- 输入槽：inputs = {"slot": [resource_id]}，slot 取自参数表中
  image/video/audio 类型参数的 key（multiple 参数可多 id）。
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.models import GenerationType, GenerationTypeConfigVersion, ImageProviderConfig, Resource, WorkflowVersion
from app.schemas.assistant import GenerationDraftIn

logger = logging.getLogger(__name__)

MEDIA_SLOTS = {"image", "video", "audio"}
MAX_COUNT = 8


def runtime_workflows(db: Session, gt: GenerationType) -> list[dict]:
    from app.services.generation_type_config_service import build_runtime_workflows

    published = db.get(GenerationTypeConfigVersion, gt.published_config_version_id) if gt.published_config_version_id else None
    return build_runtime_workflows(db, gt, published.config if published else {})


def _slot_specs(specs: list[dict]) -> list[dict]:
    return [s for s in specs if s.get("type") in MEDIA_SLOTS]


def draft_generation(db: Session, user: Any, args: dict) -> dict:
    """draft_generation 工具入口：校验并规范化一次生成提案。"""
    try:
        body = GenerationDraftIn(**{
            "code": args.get("code"),
            "params": args.get("params") or {},
            "inputs": args.get("inputs") or {},
            "count": args.get("count") or 1,
            "name": args.get("name") or "",
            "execution": args.get("execution"),
            "workflow_version_id": args.get("workflow_version_id"),
        })
    except Exception as exc:  # noqa: BLE001 — pydantic 校验错误折叠为结构化错误
        logger.info("draft_generation invalid args: %s", exc)
        return {"ok": False, "code": "invalid_args", "message": f"提案参数无效：{exc}"}

    gt = (
        db.query(GenerationType)
        .filter(
            GenerationType.code == body.code,
            GenerationType.enabled.is_(True),
            GenerationType.deleted_at.is_(None),
        )
        .first()
    )
    if gt is None:
        return {"ok": False, "code": "type_not_found", "message": f"生成类型不存在或未启用：{body.code}"}

    missing: list[str] = []
    warnings: list[str] = []

    if body.execution == "gemini_image" or (body.execution is None and gt.code == "mixed"):
        return _draft_gemini(db, user, gt, body, missing, warnings)
    return _draft_comfyui(db, user, gt, body, missing, warnings)


def _draft_gemini(
    db: Session,
    user: Any,
    gt: GenerationType,
    body: GenerationDraftIn,
    missing: list[str],
    warnings: list[str],
) -> dict:
    """Gemini 对话式改图/生图提案（gallery.py:137 provider_inputs 同规则）。"""
    from app.services.generation_type_service import get_select_options

    provider = (
        db.query(ImageProviderConfig)
        .filter(ImageProviderConfig.enabled.is_(True))
        .order_by(ImageProviderConfig.is_default.desc(), ImageProviderConfig.id)
        .first()
    )
    if provider is None:
        return {
            "ok": False,
            "code": "provider_unavailable",
            "message": "Gemini 图片提供方未启用，改图请走 ComfyUI 工作流路径",
        }

    params = dict(body.params or {})
    prompt = str(params.get("prompt") or "").strip()
    if not prompt:
        missing.append("prompt（图片提示词）")

    reference_ids = _merge_slot_ids(body, "reference_resource_ids")
    for rid in reference_ids:
        resource = db.get(Resource, int(rid))
        if (
            resource is None
            or resource.deleted_at is not None
            or resource.media_type != "image"
            or (user.id is not None and resource.owner_id not in (None, user.id) and resource.visibility != "public")
        ):
            return {"ok": False, "code": "bad_reference", "message": f"参考图片不可用：#{rid}"}

    size = params.get("size")
    if size in (None, ""):
        size = "1024x1024"
        warnings.append("未指定尺寸，默认 1024x1024")
    allowed_sizes = {str(o.get("value")) for o in get_select_options(db, "image_size") if isinstance(o, dict)}
    if allowed_sizes and str(size) not in allowed_sizes:
        return {"ok": False, "code": "bad_size", "message": f"尺寸 {size} 不在可选列表内"}

    execution = {
        "__execution_provider": "gemini_image",
        "__provider_config_id": provider.id,
        "__provider_name": provider.name,
        "__provider_model": provider.model,
        "__mode": "edit" if reference_ids else "generate",
    }
    normalized = {
        "prompt": prompt,
        "reference_resource_ids": reference_ids,
        "size": str(size),
    }
    slots = {"reference_resource_ids": reference_ids} if reference_ids else {}
    return {
        "ok": not missing,
        **({"code": "invalid_params", "message": "请补充：" + "、".join(missing)} if missing else {}),
        "type_id": gt.id,
        "type_code": gt.code,
        "type_name": gt.name,
        "execution": "gemini_image",
        "count": body.count,
        "normalized_params": {**execution, **normalized},
        "slots": slots,
        "missing": missing,
        "warnings": warnings,
        "total": 1,
    }


def _draft_comfyui(
    db: Session,
    user: Any,
    gt: GenerationType,
    body: GenerationDraftIn,
    missing: list[str],
    warnings: list[str],
) -> dict:
    """ComfyUI 工作流路径：默认工作流版本 + validate_task_params。"""
    from app.services.workflow_service import validate_task_params

    from app.short_drama.free_canvas_run import _coerce_param_values, _fill_param_defaults, _prompt_text_key

    choices = runtime_workflows(db, gt)
    choice = next((w for w in choices if (w["workflow_version_id"] == body.workflow_version_id
                                          if body.workflow_version_id else w["is_default"])), None)
    if not choice:
        if body.workflow_version_id:
            return {"ok": False, "code": "version_not_found", "message": "该版本未绑定到此生成类型或已停用"}
        return {"ok": False, "code": "no_workflow", "message": f"生成类型 {gt.code} 没有已启用的工作流"}
    version = db.get(WorkflowVersion, choice["workflow_version_id"])
    specs = choice["parameters"]
    params = dict(body.params)
    keys = {s["key"] for s in specs}
    prompt_key = _prompt_text_key(specs)
    if prompt_key and "prompt" not in keys and "prompt" in params:
        params.setdefault(prompt_key, params.pop("prompt"))
    slots_by_key = {s["key"]: s for s in _slot_specs(specs)}
    images = [k for k, s in slots_by_key.items() if s["type"] == "image"]
    if len(images) == 1:
        for alias in ("input_image", "image"):
            if alias not in keys and alias in params:
                params.setdefault(images[0], params.pop(alias))
    for slot, ids in body.inputs.items():
        key = slot.removesuffix("__mask")
        if key not in keys and key in ("image", "input_image") and len(images) == 1:
            key = images[0]
        if key not in slots_by_key:
            missing.append(f"未知素材槽 {slot}，可用槽位：{', '.join(slots_by_key) or '无'}")
        elif slot.endswith("__mask"):
            if len(ids) == 1 and key in images:
                params[key + "__mask"] = ids[0]
            else:
                missing.append(f"{slot} 需要一张遮罩图")
        elif ids:
            params[key] = list(ids)
    _fill_param_defaults(db, params, specs)
    _coerce_param_values(params, specs)
    clean, errors = validate_task_params(db, version, params, user.id)
    missing.extend(errors)
    for spec in specs:
        key = spec["key"]
        if spec.get("required") and clean.get(key) in (None, "", []):
            missing.append(str(spec.get("label") or key))
    if gt.code in ("i2v", "img2prompt") and images and not any(clean.get(key) for key in images):
        missing.append("请提供图片素材，输入槽：" + ", ".join(images))
    missing = list(dict.fromkeys(missing))

    if body.workflow_version_id is None and version is not None:
        warnings.append(f"将使用工作流「{version.workflow.name}」v{version.version}")

    slot_map = {str(s.get("key")): s for s in _slot_specs(specs)}
    slots = {}
    for key, spec in slot_map.items():
        value = clean.get(key)
        if value in (None, "", []):
            continue
        ids = value if isinstance(value, list) else [value]
        slots[key] = [int(i) for i in ids]

    return {
        "ok": not missing,
        **({"code": "invalid_params", "message": "；".join(missing)} if missing else {}),
        "type_id": gt.id,
        "type_code": gt.code,
        "type_name": gt.name,
        "execution": "comfyui",
        "count": body.count,
        "workflow_version_id": version.id if version is not None else None,
        "normalized_params": clean,
        "slots": slots,
        "missing": missing,
        "warnings": warnings,
        "total": 1,
    }


def _merge_slot_ids(body: GenerationDraftIn, key: str) -> list[int]:
    """reference ids：inputs.reference_resource_ids 或 params.reference_resource_ids。"""
    ids: list[int] = []
    seen: set[int] = set()
    for source in (body.inputs.get(key) if key in (body.inputs or {}) else None, body.params.get(key)):
        if not source:
            continue
        raw = source if isinstance(source, list) else [source]
        for item in raw:
            try:
                rid = int(item)
            except (TypeError, ValueError):
                continue
            if rid not in seen:
                seen.add(rid)
                ids.append(rid)
    return ids[:5]
