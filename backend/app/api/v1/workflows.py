"""工作流路由 /api/v1/workflows。"""
from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Response, status

from app.core.deps import CurrentUser, DBSession
from app.comfy.formats import NODE_TYPE_RULES, match_input_field, parse_api_json, title_matches_parameter
from app.models import GenerationType, Workflow, WorkflowVersion
from app.services import workflow_service
from app.schemas.schemas import WorkflowCreateIn, WorkflowOut, WorkflowPatchIn, WorkflowVersionIn, WorkflowVersionOut

router = APIRouter(prefix="/workflows", tags=["workflows"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sanitize_name(name: str) -> str:
    """Windows 安全目录名：去非法字符与结尾点空格，保留字加前缀，空值兜底。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name).strip(" .")
    if not cleaned:
        cleaned = "workflow"
    if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", cleaned):
        cleaned = f"_{cleaned}"
    return cleaned[:80] or "workflow"


def _export_one(db, w: Workflow) -> dict:
    """单个工作流的完整导出：基本信息 + 全部版本的 api_json/param_schema/output_mapping。"""
    versions = (
        db.query(WorkflowVersion)
        .filter(WorkflowVersion.workflow_id == w.id)
        .order_by(WorkflowVersion.version.asc())
        .all()
    )
    return {
        "id": w.id,
        "name": w.name,
        "description": w.description,
        "media_type": w.media_type,
        "generation_type_id": w.generation_type_id,
        "tags": w.tags or [],
        "current_version_id": w.current_version_id,
        "versions": [
            {
                "version": v.version,
                "current": v.id == w.current_version_id,
                "ui_json": v.ui_json,
                "api_json": v.api_json,
                "param_schema": v.param_schema or [],
                "output_mapping": v.output_mapping or {},
                "text_output_config": v.text_output_config or {},
            }
            for v in versions
        ],
    }


@router.get("/export")
def export_workflows(
    user: CurrentUser,
    db: DBSession,
    workflow_id: int | None = None,
    media_type: str | None = None,
) -> dict:
    """导出工作流：默认全部（active），可用 workflow_id 导出单个，media_type 过滤。

    返回 JSON 供用户保存为 .json 文件；同文件可通过 POST /workflows/import 回灌。
    逐文件导出走 GET /export_zip（每个工作流一个 JSON + 版本子目录，打包 zip）。
    """
    q = db.query(Workflow).filter(Workflow.status == "active")
    if workflow_id:
        q = q.filter(Workflow.id == workflow_id)
    if media_type:
        q = q.filter(Workflow.media_type == media_type)
    workflows = q.order_by(Workflow.id.asc()).all()
    return {
        "format": "comfyui-console-workflows-export",
        "exported_at": _now_iso(),
        "count": len(workflows),
        "workflows": [_export_one(db, w) for w in workflows],
    }


@router.get("/export_zip")
def export_workflows_zip(
    user: CurrentUser,
    db: DBSession,
    workflow_id: int | None = None,
    media_type: str | None = None,
) -> Response:
    """逐文件导出：每个工作流一个目录 {name}/，内含 workflow.json + versions/v{no}.api.json + v{no}.ui.json，打包 zip 下载。

    文件名做系统级清洗（Windows 保留字/非法字符），重名追加 -2/-3；media_type 过滤与 /export 相同。
    """
    q = db.query(Workflow).filter(Workflow.status == "active")
    if workflow_id:
        q = q.filter(Workflow.id == workflow_id)
    if media_type:
        q = q.filter(Workflow.media_type == media_type)
    workflows = q.order_by(Workflow.id.asc()).all()
    if not workflows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有可导出的工作流")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        used_dirs: set[str] = set()
        for w in workflows:
            base = _sanitize_name(str(w.name))
            directory = base
            suffix = 2
            while directory in used_dirs:
                directory = f"{base}-{suffix}"  # 同名工作流目录去重
                suffix += 1
            used_dirs.add(directory)
            exported = _export_one(db, w)
            current_version_id = exported.get("current_version_id")
            meta = {k: exported[k] for k in exported if k != "versions"}
            meta["version_count"] = len(exported.get("versions") or [])
            zf.writestr(f"{directory}/workflow.json", json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
            for v in exported.get("versions") or []:
                vdir = f"{directory}/versions"
                zf.writestr(f"{vdir}/v{v['version']}.api.json", json.dumps(v.get("api_json"), ensure_ascii=False, indent=2) + "\n")
                if v.get("ui_json") is not None:
                    zf.writestr(f"{vdir}/v{v['version']}.ui.json", json.dumps(v.get("ui_json"), ensure_ascii=False, indent=2) + "\n")
                for tail, key in (("params", "param_schema"), ("output_mapping", "output_mapping"), ("text_output", "text_output_config")):
                    if v.get(key):
                        zf.writestr(f"{vdir}/v{v['version']}.{tail}.json", json.dumps(v.get(key), ensure_ascii=False, indent=2) + "\n")
                if v.get("version") == current_version_id:
                    zf.writestr(f"{vdir}/v{v['version']}.CURRENT.txt", "当前生效版本\n")
        manifest = {
            "format": "comfyui-console-workflows-export-zip",
            "exported_at": _now_iso(),
            "count": len(workflows),
            "workflows": [{"name": str(w.name), "media_type": w.media_type, "versions": db.query(WorkflowVersion).filter(WorkflowVersion.workflow_id == w.id).count()} for w in workflows],
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    filename = f"workflows-export-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Backup-Filename": filename,
            "Access-Control-Expose-Headers": "X-Backup-Filename, Content-Disposition",
        },
    )


@router.post("/import", status_code=201)
def import_workflows(body: dict, user: CurrentUser, db: DBSession) -> dict:
    """导入工作流（与 /export 的 JSON 配对）：逐个 create_workflow + add_version。

    - name 已存在（active & 同 media_type）→ 跳过（created=False）
    - 生成类型缺失/媒体不一致 → 跳过并记 reason（缺失类型时不阻断导入：generation_type_id 置空，保持工作流可用）
    - 单条失败不影响其余；返回 {total,created,skipped,errors,results,workflows}
    """
    if body.get("format") != "comfyui-console-workflows-export":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "无法识别的工作流导出文件（需要本平台导出的 JSON）")
    items = body.get("workflows")
    if not isinstance(items, list):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "导出文件缺少 workflows 数组")
    results: list[dict] = []
    existing = {(w.name, w.media_type) for w in db.query(Workflow).filter(Workflow.status == "active").all()}
    for raw in items:
        if not isinstance(raw, dict) or not raw.get("name"):
            results.append({"name": raw.get("name") if isinstance(raw, dict) else None, "status": "error", "error": "缺少工作流名称"})
            continue
        media_type = raw.get("media_type") or "image"
        name = str(raw["name"]).strip()
        if (name, media_type) in existing:
            results.append({"name": name, "status": "skipped", "reason": "同名工作流已存在"})
            continue
        try:
            versions = raw.get("versions") or []
            if not versions:
                raise ValueError("没有可导入的版本")
            generation_type_id: int | None = raw.get("generation_type_id")
            gt_reason = None
            if generation_type_id is not None:
                gt = db.get(GenerationType, generation_type_id)
                if not gt:
                    generation_type_id = None
                    gt_reason = "原生成类型不存在（可稍后在生成类型设置里重新归属）"
                elif gt.media_type != media_type:
                    generation_type_id = None
                    gt_reason = "原生成类型媒体类型不一致（可稍后重新归属）"
            wf = workflow_service.create_workflow(
                db,
                WorkflowCreateIn(
                    name=name,
                    description=raw.get("description") or "",
                    media_type=media_type,
                    generation_type_id=generation_type_id,
                    tags=raw.get("tags") or [],
                ),
                user.id,
            )
            chosen_version = None
            for v in versions:
                if not isinstance(v, dict) or not v.get("api_json"):
                    continue
                created_v = workflow_service.add_version(
                    db,
                    wf.id,
                    WorkflowVersionIn(
                        ui_json=v.get("ui_json"),
                        api_json=v["api_json"],
                        param_schema=v.get("param_schema") or [],
                        output_mapping=v.get("output_mapping") or {},
                        text_output_config=v.get("text_output_config") or None,
                    ),
                )
                if v.get("current", False):
                    chosen_version = created_v.id
            # 导出的 current 标记优先：把标记版本重新设为 current（add_version 逐个会覆盖 current_version_id）
            marked = [v for v in versions if v.get("current")]
            if marked and wf.current_version_id:
                target = marked[-1]
                match = next(
                    (row for row in db.query(WorkflowVersion).filter(WorkflowVersion.workflow_id == wf.id).all()
                     if row.version == target.get("version")),
                    None,
                )
                if match:
                    wf.current_version_id = match.id
                    db.commit()
            existing.add((name, media_type))
            results.append({
                "name": name,
                "workflow_id": wf.id,
                "status": "created",
                "versions": len(versions),
                "note": gt_reason or ("生成类型归属已保留" if generation_type_id is not None else None),
            })
        except ValueError as exc:
            db.rollback()
            results.append({"name": name, "status": "skipped", "reason": str(exc)})
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            results.append({"name": name, "status": "error", "error": str(exc)[:200]})
    created_rows = []
    for r in results:
        wid = r.get("workflow_id")
        if wid:
            wf = db.get(Workflow, wid)
            if wf:
                created_rows.append(WorkflowOut.model_validate(wf))
    return {
        "total": len(results),
        "created": sum(1 for r in results if r.get("status") == "created"),
        "skipped": sum(1 for r in results if r.get("status") == "skipped"),
        "errors": sum(1 for r in results if r.get("status") == "error"),
        "results": results,
        "workflows": created_rows,
    }


@router.post("/parse", response_model=None)


@router.post("/parse", response_model=None)
def parse_json(user: CurrentUser, body: dict, db: DBSession) -> dict:
    """解析 ComfyUI API JSON。

    如果传入 generation_type_code，则以该类型的参数模板为基准返回参数映射框架，
    让用户把 JSON 节点映射到固定参数上。否则自动识别。
    """
    api_json = body.get("api_json")
    if not api_json or not isinstance(api_json, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请提供有效的 API JSON 对象")

    gt_code = body.get("generation_type_code")
    if gt_code:
        # 以生成类型参数模板为基准
        from app.services.generation_type_service import PARAM_TEMPLATES, get_all_select_options
        # V2 配置编辑器传入当前草稿参数，匹配必须以用户正在设计的参数为准；
        # 未传入时继续兼容 V1 固定模板调用方。
        supplied_parameters = body.get("parameters")
        template = supplied_parameters if isinstance(supplied_parameters, list) else PARAM_TEMPLATES.get(gt_code, [])
        select_options = get_all_select_options(db)
        # 解析节点列表
        auto = parse_api_json(api_json)
        # 构建参数映射框架：每个参数带 node/path 留空，type/label/default 来自模板
        params = []
        used_media_nodes: set[str] = set()
        for p in template:
            if not isinstance(p, dict) or not p.get("key") or not p.get("type"):
                continue
            item = dict(p)
            # 页面联动等配置不属于工作流参数映射，避免写入版本快照。
            item.pop("visible_when", None)
            item.pop("help", None)
            # select 类型补上 options
            if item.get("options_from"):
                item["options"] = select_options.get(item["options_from"], [])
            # 尝试自动匹配节点
            matched_node = ""
            matched_path = ""
            key = str(item.get("key") or "")
            param_type = str(item.get("type") or "")
            for node_id, node in api_json.items():
                ct = node.get("class_type", "")
                inputs = node.get("inputs", {}) or {}
                rule = NODE_TYPE_RULES.get(ct, {})
                if not rule.get("params"):
                    continue
                for field, spec in rule["params"].items():
                    is_media_match = (
                        item.get("type") in ("image", "video", "audio")
                        and spec.get("type") == item.get("type")
                        and str(node_id) not in used_media_nodes
                    )
                    is_prompt_match = key == "prompt" and rule.get("is_prompt") and field == "text"
                    is_negative_match = key == "negative_prompt" and rule.get("is_negative_prompt") and field == "text"
                    if field == key or spec.get("label") == item.get("label") or is_media_match or is_prompt_match or is_negative_match:
                        actual_field = match_input_field(inputs, param_type, field)
                        if not actual_field:
                            continue
                        matched_node = node_id
                        matched_path = f"inputs.{actual_field}"
                        break
                if matched_node:
                    break
            if not matched_node:
                for node_id, node in api_json.items():
                    inputs = node.get("inputs", {}) or {}
                    title = str((node.get("_meta") or {}).get("title", ""))
                    if not title_matches_parameter(title, key, str(item.get("label") or "")):
                        continue
                    field = match_input_field(inputs, param_type)
                    if field:
                        matched_node = node_id
                        matched_path = f"inputs.{field}"
                        break
            item["node"] = matched_node
            item["path"] = matched_path
            if matched_node and item.get("type") in ("image", "video", "audio"):
                used_media_nodes.add(str(matched_node))
            params.append(item)

        return {
            "nodes": auto["nodes"],
            "param_schema": params,
            "output_mapping": auto["output_mapping"],
            "suggested_name": auto["suggested_name"],
            "media_type": auto["media_type"],
            "template_source": gt_code,
        }
    else:
        return parse_api_json(api_json)


@router.get("", response_model=list[WorkflowOut])
def list_(
    user: CurrentUser,
    db: DBSession,
    media_type: str | None = None,
    generation_type_code: str | None = None,
) -> list[WorkflowOut]:
    return [WorkflowOut.model_validate(w) for w in workflow_service.list_workflows(db, media_type, generation_type_code)]


@router.post("", response_model=WorkflowOut, status_code=201)
def create(body: WorkflowCreateIn, user: CurrentUser, db: DBSession) -> WorkflowOut:
    try:
        workflow = workflow_service.create_workflow(db, body, user.id)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return WorkflowOut.model_validate(workflow)


@router.patch("/{workflow_id}", response_model=WorkflowOut)
def patch_workflow(
    workflow_id: int,
    body: WorkflowPatchIn,
    user: CurrentUser,
    db: DBSession,
) -> WorkflowOut:
    workflow = db.get(Workflow, workflow_id)
    if not workflow or workflow.status != "active":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "工作流不存在")
    try:
        workflow = workflow_service.patch_workflow(db, workflow, body.name)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return WorkflowOut.model_validate(workflow)


@router.post("/{workflow_id}/versions", response_model=WorkflowVersionOut, status_code=201)
def add_version(workflow_id: int, body: WorkflowVersionIn, user: CurrentUser, db: DBSession) -> WorkflowVersionOut:
    try:
        v = workflow_service.add_version(db, workflow_id, body)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    return WorkflowVersionOut.model_validate(v)


@router.get("/{workflow_id}/versions/{version_id}/detail")
def get_version_detail(workflow_id: int, version_id: int, user: CurrentUser, db: DBSession) -> dict:
    """获取工作流版本详情：api_json、param_schema、output_mapping，以及解析出的节点列表。"""
    v = db.get(WorkflowVersion, version_id)
    if not v or v.workflow_id != workflow_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "版本不存在")
    from app.comfy.formats import parse_api_json
    auto = parse_api_json(v.api_json or {})
    return {
        "id": v.id,
        "version": v.version,
        "api_json": v.api_json,
        "param_schema": v.param_schema or [],
        "output_mapping": v.output_mapping or {},
        "text_output_config": v.text_output_config or {},
        "nodes": auto["nodes"],
    }


@router.patch("/{workflow_id}/versions/{version_id}")
def update_version(
    workflow_id: int,
    version_id: int,
    body: dict,
    user: CurrentUser,
    db: DBSession,
) -> dict:
    """更新工作流版本的参数映射和输出映射。"""
    v = db.get(WorkflowVersion, version_id)
    if not v or v.workflow_id != workflow_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "版本不存在")
    if "param_schema" in body:
        v.param_schema = body["param_schema"]
    if "output_mapping" in body:
        v.output_mapping = body["output_mapping"]
    if "api_json" in body:
        v.api_json = body["api_json"]
    if "text_output_config" in body:
        v.text_output_config = body["text_output_config"]
    db.commit()
    db.refresh(v)
    return {"ok": True, "id": v.id}


@router.post("/{workflow_id}/versions/{version_id}/test")
async def test_version(
    workflow_id: int,
    version_id: int,
    body: dict,
    user: CurrentUser,
    db: DBSession,
) -> dict:
    node_id = body.get("node_id")
    params = body.get("params", {})
    if not node_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "缺少 node_id")
    try:
        return await workflow_service.test_execute(db, version_id, int(node_id), params, user.id)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"节点执行失败：{e}")


@router.delete("/{workflow_id}", status_code=204, response_model=None)
def delete(workflow_id: int, user: CurrentUser, db: DBSession) -> None:
    wf = db.get(Workflow, workflow_id)
    if not wf:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "工作流不存在")
    wf.status = "deleted"
    db.commit()
