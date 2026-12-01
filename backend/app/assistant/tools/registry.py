"""AI 助手工具注册表（docs/v4 §5.5「工具即权限」）。

- 每个工具 = ToolSpec(name/description/args_schema/handler/admin_only)。
- 角色过滤：普通用户不可见的 Admin 工具不进入 tools 载荷，
  系统提示词也不会提及（附录 B 边界段）。
- L0 共 14 个文档工具 + 2 个只读扩展（storage_usage / list_provider_texts）。
"""
from __future__ import annotations

import logging
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.assistant.tools import canvas, danger, generation, global_assets, query, timeline

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    handler: Callable[[Session, Any, dict], dict]
    args_schema: dict = field(default_factory=dict)
    admin_only: bool = False


# --------------------------------------------------------------- L0 只读

L0_TOOLS: dict[str, ToolSpec] = {
    "get_workspace_overview": ToolSpec(
        name="get_workspace_overview",
        description="工作区总览：任务总数/今日/进行中/失败、素材总数、节点在线情况。普通用户只统计本人数据。",
        handler=query.get_workspace_overview,
        args_schema={},
    ),
    "list_generation_types": ToolSpec(
        name="list_generation_types",
        description="列出系统内启用的生成类型（生图/生视频/音频/工具），可选按 media_type 过滤。",
        handler=query.list_generation_types,
        args_schema={
            "type": "object",
            "properties": {
                "media_type": {
                    "type": "string",
                    "enum": ["image", "video", "audio", "tool"],
                    "description": "按输出媒体类型过滤，不传返回全部",
                }
            },
        },
    ),
    "get_generation_capability": ToolSpec(
        name="get_generation_capability",
        description="查询某个生成类型的参数表：参数键/类型/必填/默认值/可选项、输入槽（图片/视频/音频）、是否支持 Gemini 执行。",
        handler=query.get_generation_capability,
        args_schema={
            "type": "object",
            "properties": {"code": {"type": "string", "description": "生成类型 code，如 t2i、start_end"}},
            "required": ["code"],
        },
    ),
    "list_workflows": ToolSpec(
        name="list_workflows",
        description="列出工作流（名称/当前版本/参数键摘要），不返回工作流原始 JSON。",
        handler=query.list_workflows,
        args_schema={
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "按生成类型 code 过滤"},
                "media_type": {"type": "string", "description": "按媒体类型过滤"},
            },
        },
    ),
    "list_tasks": ToolSpec(
        name="list_tasks",
        description="查询当前用户的任务列表（状态/进度/错误摘要/创建时间），强制只看本人；仅统计，不含全站。",
        handler=query.list_tasks,
        args_schema={
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["active", "PENDING", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"],
                    "description": "active 表示进行中",
                },
                "media": {"type": "string", "enum": ["image", "video", "audio"]},
                "keyword": {"type": "string"},
                "since_days": {"type": "integer", "description": "只看最近 N 天"},
                "limit": {"type": "integer", "maximum": 10},
            },
        },
    ),
    "get_task": ToolSpec(
        name="get_task",
        description="查询单个任务详情：参数摘要、最近事件、产出素材缩略图 URL。只能查本人任务。",
        handler=query.get_task,
        args_schema={
            "type": "object",
            "properties": {"task_id": {"type": "integer"}},
            "required": ["task_id"],
        },
    ),
    "list_resources": ToolSpec(
        name="list_resources",
        description="查询素材库（本人素材）：文件名/类型/尺寸/时长/缩略图 URL，可按类型、关键词、目录、时间过滤。",
        handler=query.list_resources,
        args_schema={
            "type": "object",
            "properties": {
                "media_type": {"type": "string", "enum": ["image", "video", "audio"]},
                "keyword": {"type": "string"},
                "folder_id": {"type": "integer"},
                "since_days": {"type": "integer"},
                "limit": {"type": "integer", "maximum": 10},
            },
        },
    ),
    "get_resource": ToolSpec(
        name="get_resource",
        description="查询单个素材元信息与访问 URL（缩略图/原文件）。只能查本人素材。",
        handler=query.get_resource,
        args_schema={
            "type": "object",
            "properties": {"resource_id": {"type": "integer"}},
            "required": ["resource_id"],
        },
    ),
    "storage_usage": ToolSpec(
        name="storage_usage",
        description="查询本人素材存储用量分类统计。",
        handler=query.storage_usage,
        args_schema={},
    ),
    "search_prompts": ToolSpec(
        name="search_prompts",
        description="检索提示词库：本人私有 + 全部公开提示词，按关键词/分类过滤。",
        handler=query.search_prompts,
        args_schema={
            "type": "object",
            "properties": {
                "keyword": {"type": "string"},
                "category": {"type": "integer", "description": "分类 id"},
                "limit": {"type": "integer", "maximum": 10},
            },
        },
    ),
    "get_runtime_status": ToolSpec(
        name="get_runtime_status",
        description="运行时状态：调度器是否在跑、队列深度、正在执行数、Gemini 通道占用（管理员）。",
        handler=query.get_runtime_status,
        args_schema={},
        admin_only=True,
    ),
    "list_nodes": ToolSpec(
        name="list_nodes",
        description="列出 ComfyUI 计算节点：名称/状态/最大并发（管理员；不含内网地址）。",
        handler=query.list_nodes,
        args_schema={},
        admin_only=True,
    ),
    "list_ai_records": ToolSpec(
        name="list_ai_records",
        description="AI 调用记录（token/耗时/状态）：普通用户看本人，管理员可看全量。",
        handler=query.list_ai_records,
        args_schema={
            "type": "object",
            "properties": {
                "operation": {"type": "string", "description": "按 operation 关键词过滤"},
                "limit": {"type": "integer", "maximum": 10},
            },
        },
    ),
    "list_provider_texts": ToolSpec(
        name="list_provider_texts",
        description="查询已配置的文本 AI 供应商（名称/模型/启用状态；不包含密钥）。",
        handler=query.list_provider_texts,
        args_schema={},
    ),
    "list_shares": ToolSpec(
        name="list_shares",
        description="查询本人创建的素材分享记录（是否撤销/过期时间）。",
        handler=query.list_shares,
        args_schema={"type": "object", "properties": {"limit": {"type": "integer", "maximum": 10}}},
    ),
    "get_config_draft": ToolSpec(
        name="get_config_draft",
        description="查看某生成类型当前发布配置摘要（登录即可读，超长截断）。",
        handler=query.get_config_draft,
        args_schema={
            "type": "object",
            "properties": {"type_id": {"type": "integer"}},
            "required": ["type_id"],
        },
    ),
    "get_canvas_state": ToolSpec(
        name="get_canvas_state",
        description="读取自由画布当前节点、连线、提示词与失败报错（用于画布顾问分析、排障或编排前侦察）。",
        handler=canvas.get_canvas_state,
        args_schema={
            "type": "object",
            "properties": {"board_id": {"type": "integer", "description": "可选，不传则读取最近更新的画布"}},
        },
    ),
    "get_timeline_state": ToolSpec(
        name="get_timeline_state",
        description="读取当前自由画布激活剪辑时间轴的所有视频/图片片段、起止时间、转场、变速倒放、音轨、字幕与渲染状态。",
        handler=timeline.get_timeline_state,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer", "description": "可选，不传读最近画布"},
                "timeline_id": {"type": "integer", "description": "可选，不传读默认时间轴"},
            },
        },
    ),
    "list_global_assets": ToolSpec(
        name="list_global_assets",
        description="检索全站共享的角色库与场景道具库（支持按 character/scene_prop/scene/prop、关键词 q 或标签 tag 筛选）。",
        handler=global_assets.list_global_assets,
        args_schema={
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["character", "scene_prop", "scene", "prop"]},
                "q": {"type": "string", "description": "名称、别名或描述关键词"},
                "tag": {"type": "string", "description": "标签筛选"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
            },
        },
    ),
    "get_global_asset": ToolSpec(
        name="get_global_asset",
        description="查看全站资产库中指定角色/场景/道具的完整档案、造型变体与历史版本。",
        handler=global_assets.get_global_asset,
        args_schema={
            "type": "object",
            "properties": {"asset_id": {"type": "integer"}},
            "required": ["asset_id"],
        },
    ),
}


# --------------------------------------------------------------- L1 写提案（draft only；执行需两阶段确认）

L1_TOOLS: dict[str, ToolSpec] = {
    "draft_generation": ToolSpec(
        name="draft_generation",
        description=(
            "生成提案：校验并规范化一次生图/生视频/音频/工具任务（17 类配置驱动），"
            "返回规范化参数、素材槽位、缺失项与警告。本工具不执行任务；"
            "提案经用户在确认卡上确认后才会提交（两阶段确认）。"
        ),
        handler=generation.draft_generation,
        args_schema={
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "生成类型 code，如 t2i、mixed、start_end"},
                "params": {"type": "object", "description": "参数键值（prompt/size/seed 等）"},
                "inputs": {
                    "type": "object",
                    "description": "素材槽位：slot -> [resource_id]，如 {\"input_image\": [12]}",
                    "additionalProperties": {"type": "array", "items": {"type": "integer"}},
                },
                "count": {"type": "integer", "minimum": 1, "maximum": 8, "default": 1},
                "name": {"type": "string", "description": "批次名，可省"},
                "execution": {"type": "string", "enum": ["comfyui", "gemini_image"]},
                "workflow_version_id": {"type": "integer", "description": "显式工作流版本，可省"},
            },
            "required": ["code"],
        },
    ),
    "canvas_add_assets": ToolSpec(
        name="canvas_add_assets",
        description="在当前自由画布添加素材库图片/视频节点（前端桥接直接生效，支持 Ctrl+Z 撤销）。",
        handler=canvas.canvas_add_assets,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "resource_ids": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["resource_ids"],
        },
    ),
    "canvas_upsert_nodes": ToolSpec(
        name="canvas_upsert_nodes",
        description="在当前自由画布新增或修改节点（如润色选中节点的提示词、新建便签或生成节点；前端桥接直接生效且可撤销）。",
        handler=canvas.canvas_upsert_nodes,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "label": {"type": "string", "description": "本次变更在历史记录中显示的标题"},
                "nodes": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["nodes"],
        },
    ),
    "canvas_connect_nodes": ToolSpec(
        name="canvas_connect_nodes",
        description="在当前自由画布建立节点连线（前端桥接直接生效且可撤销）。",
        handler=canvas.canvas_connect_nodes,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "edges": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["edges"],
        },
    ),
    "canvas_layout_nodes": ToolSpec(
        name="canvas_layout_nodes",
        description="整理当前自由画布节点排版（align_left/align_top/distribute_h/distribute_v/auto_grid；前端桥接可撤销）。",
        handler=canvas.canvas_layout_nodes,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "mode": {"type": "string", "enum": ["align_left", "align_top", "distribute_h", "distribute_v", "auto_grid"]},
                "node_ids": {"type": "array", "items": {"type": "integer"}},
            },
        },
    ),
    "canvas_build_pipeline": ToolSpec(
        name="canvas_build_pipeline",
        description="在当前自由画布一键铺设多步子图（如文生图→图生视频多个节点及连线，作为单条可撤销历史记录）。",
        handler=canvas.canvas_build_pipeline,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "label": {"type": "string"},
                "nodes": {"type": "array", "items": {"type": "object"}},
                "edges": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["nodes"],
        },
    ),
    "upsert_global_asset": ToolSpec(
        name="upsert_global_asset",
        description="在全站共享角色库或场景道具库创建或更新条目（支持设定外貌/场景提示词、主参考图及追加造型变体）。",
        handler=global_assets.upsert_global_asset,
        args_schema={
            "type": "object",
            "properties": {
                "asset_id": {"type": "integer", "description": "传入则更新已有资产；省略则新建"},
                "kind": {"type": "string", "enum": ["character", "scene", "prop"]},
                "name": {"type": "string"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
                "prompt_snippet": {"type": "string"},
                "negative_prompt": {"type": "string"},
                "primary_resource_id": {"type": "integer"},
                "reference_resource_ids": {"type": "array", "items": {"type": "integer"}},
                "variant_name": {"type": "string", "description": "可选，同步追加的造型/状态变体名称"},
                "variant_prompt": {"type": "string"},
                "variant_resource_id": {"type": "integer"},
            },
        },
    ),
    "canvas_place_global_assets": ToolSpec(
        name="canvas_place_global_assets",
        description="把全站角色/场景/道具投放至当前自由画布；若指定 target_generator_node_id，会自动连入空闲参考图槽位并注入提示词（支持撤销）。",
        handler=global_assets.canvas_place_global_assets,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "asset_ids": {"type": "array", "items": {"type": "integer"}, "description": "简化写法：资产 ID 列表"},
                "asset_items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "asset_id": {"type": "integer"},
                            "variant_id": {"type": "integer"},
                        },
                        "required": ["asset_id"],
                    },
                },
                "target_generator_node_id": {"type": "integer", "description": "可选，目标生成节点 ID"},
                "inject_prompt": {"type": "boolean", "default": True},
            },
        },
    ),
    "canvas_run_nodes": ToolSpec(
        name="canvas_run_nodes",
        description="运行自由画布中的生成节点（消耗算力，会产出确认卡等待用户批准）。",
        handler=canvas.canvas_run_nodes,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "node_ids": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["board_id", "node_ids"],
        },
    ),
    "canvas_delete_nodes": ToolSpec(
        name="canvas_delete_nodes",
        description="删除自由画布中的指定节点（破坏性操作，会产出确认卡等待用户批准）。",
        handler=canvas.canvas_delete_nodes,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "node_ids": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["board_id", "node_ids"],
        },
    ),
    "timeline_add_clips": ToolSpec(
        name="timeline_add_clips",
        description="将画布媒体节点或素材库资源加入时间轴主画面轨或音轨（前端桥接执行，支持 Ctrl+Z 撤销）。",
        handler=timeline.timeline_add_clips,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "node_ids": {"type": "array", "items": {"type": "integer"}, "description": "画布内容节点 ID 列表"},
                "resource_ids": {"type": "array", "items": {"type": "integer"}, "description": "素材库资源 ID 列表"},
                "insert_index": {"type": "integer", "description": "可选插入位置（0 起）"},
                "audio_role": {"type": "string", "enum": ["bgm", "voice", "sfx"]},
                "start_ms": {"type": "integer", "description": "音频入轨起点毫秒"},
                "label": {"type": "string"},
            },
        },
    ),
    "timeline_edit_clips": ToolSpec(
        name="timeline_edit_clips",
        description="批量编排时间轴片段：排序(reorder)、裁剪(trim)、分割(split)、删除(remove)、改效果(update: clip_id 或 '*' 批量加转场/变速/倒放/定格/静音/调色/运镜)、画幅设置(set_settings)。前端桥接可撤销。",
        handler=timeline.timeline_edit_clips,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "label": {"type": "string"},
                "operations": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "操作对象数组，如 {action:'update', clip_id:'*', transition_out:{type:'crossfade', duration_ms:500}} 或 {action:'reorder', clip_ids:[...]}",
                },
            },
            "required": ["operations"],
        },
    ),
    "timeline_upsert_subtitles": ToolSpec(
        name="timeline_upsert_subtitles",
        description="新增、替换或按多行台词自动均分对齐时间轴字幕条（前端桥接执行，支持 Ctrl+Z 撤销）。",
        handler=timeline.timeline_upsert_subtitles,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "label": {"type": "string"},
                "mode": {"type": "string", "enum": ["upsert", "replace", "append"]},
                "auto_text": {"type": "string", "description": "多行或整段台词文本，按字数比例铺满时间轴"},
                "start_ms": {"type": "integer"},
                "end_ms": {"type": "integer"},
                "subtitles": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "精确时间字幕条：{id?, text, start_ms, end_ms, style?}",
                },
            },
        },
    ),
    "timeline_clear": ToolSpec(
        name="timeline_clear",
        description="清空时间轴主画面/音轨/字幕（破坏性操作，必须生成确认卡等待用户批准）。",
        handler=timeline.timeline_clear,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "timeline_id": {"type": "integer"},
                "scope": {"type": "string", "enum": ["all", "video", "audio", "subtitles"]},
            },
        },
    ),
    "timeline_start_render": ToolSpec(
        name="timeline_start_render",
        description="提交时间轴后台 FFmpeg 渲染导出 MP4（高开销操作，必须生成确认卡等待用户批准）。",
        handler=timeline.timeline_start_render,
        args_schema={
            "type": "object",
            "properties": {
                "board_id": {"type": "integer"},
                "timeline_id": {"type": "integer"},
                "resolution_preset": {"type": "string", "enum": ["720p", "1080p", "source"]},
                "fps": {"type": "integer", "enum": [24, 30]},
                "write_back_canvas": {"type": "boolean"},
            },
        },
    ),
}


def tool_specs_for_role(role: str, tools_level: str = "l1") -> list[ToolSpec]:
    """普通用户不可见的 Admin 工具不注册进其工具清单。

    tools_level（settings.assistant_tools_enabled）：l0 仅只读；l1 起含写提案；
    l2/l3 起含计划单工具（L2 编排）。
    """
    specs: list[ToolSpec] = list(L0_TOOLS.values())
    if tools_level != "l0":
        specs.extend(L1_TOOLS.values())
    if tools_level == "l3":
        specs.extend(L3_TOOLS.values())
    if tools_level in ("l2", "l3", "plan"):
        specs.extend(L2_TOOLS.values())
    if role == "admin":
        specs.extend(ADMIN_TOOLS.values())
        return specs
    return [t for t in specs if not t.admin_only]


def openai_tools_payload(role: str, tools_level: str = "l1") -> list[dict]:
    """OpenAI 兼容 tools 参数载荷。"""
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": {"type": "object", "properties": {}, **t.args_schema},
            },
        }
        for t in tool_specs_for_role(role, tools_level)
    ]


# ---- handler 需要会话上下文：由 service.run_turn 以 set_plan_handler 注入 ----


def _plan_tool_placeholder(db: Session, user: Any, args: dict) -> dict:  # noqa: ARG001
    """真实实现由 service 层经 set_plan_handler 注入（需要 conversation 上下文）。"""
    return {"ok": False, "code": "plan_unavailable", "message": "计划功能上下文缺失"}


_plan_tool_handler_var: ContextVar[Callable[[Session, Any, dict], dict] | None] = ContextVar(
    "assistant_plan_tool_handler", default=None
)


def set_plan_handler(handler: Callable[[Session, Any, dict], dict]) -> Token:
    """service.run_turn 启动时注入带会话上下文的 plan handler（按请求/协程隔离）。"""
    return _plan_tool_handler_var.set(handler)


def reset_plan_handler(token: Token) -> None:
    """清理当前上下文的 plan handler，防止泄漏。"""
    _plan_tool_handler_var.reset(token)


def _effective_plan_handler() -> Callable[[Session, Any, dict], dict]:
    return _plan_tool_handler_var.get() or _plan_tool_placeholder


L2_TOOLS: dict[str, ToolSpec] = {
    "draft_plan": ToolSpec(
        name="draft_plan",
        description=(
            "计划单：把多步目标解析为 ≤8 步的执行计划（read=只读侦察，act=生成提案，"
            "wait=等待任务完成，deliver=汇总）。产出计划卡，用户批准后由服务端执行器逐步运行；"
            "计划批准不等于免确认，act 步骤仍会生成确认卡。"
        ),
        handler=_plan_tool_placeholder,  # type: ignore[name-defined] — 模块尾部重绑
        args_schema={
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "一句话目标（计划标题）"},
                "steps": {
                    "type": "array",
                    "description": "步骤列表：{step_type: read|act|wait|deliver, tool, title, args, depends_on, expect, risk_note}；args 内可用 {{stepN.result}} 占位符引用更早步骤输出",
                    "items": {"type": "object"},
                },
                "failure_policy": {"type": "string", "enum": ["stop", "skip", "retry2"], "default": "stop"},
            },
            "required": ["goal", "steps"],
        },
    ),
}


# --------------------------------------------------------------- L3 高危（全部走两阶段确认，永不免确认）

L3_TOOLS: dict[str, ToolSpec] = {
    "cancel_tasks": ToolSpec(
        name="cancel_tasks",
        description="取消进行中的任务（≤8 个，仅活动态；取消后队列立即释放）。高危操作，产出确认卡。",
        handler=danger.cancel_tasks,
        args_schema={
            "type": "object",
            "properties": {"task_ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["task_ids"],
        },
    ),
    "retry_tasks": ToolSpec(
        name="retry_tasks",
        description="重试失败或已取消的任务（≤8 个）。高危操作，产出确认卡。",
        handler=danger.retry_tasks,
        args_schema={
            "type": "object",
            "properties": {"task_ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["task_ids"],
        },
    ),
    "regenerate_task": ToolSpec(
        name="regenerate_task",
        description="按原参数重新生成一个新任务（仅已完成/失败任务）。高危操作，产出确认卡。",
        handler=danger.regenerate_task,
        args_schema={
            "type": "object",
            "properties": {"task_id": {"type": "integer"}},
            "required": ["task_id"],
        },
    ),
    "delete_resources": ToolSpec(
        name="delete_resources",
        description="把素材移入回收站（≤10 个；不物理删除，可从回收站恢复）。高危操作，产出确认卡。",
        handler=danger.delete_resources,
        args_schema={
            "type": "object",
            "properties": {"resource_ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["resource_ids"],
        },
    ),
    "test_workflow": ToolSpec(
        name="test_workflow",
        description="试跑一个工作流版本（会实际占用计算节点约 ≤2 分钟）。高危操作，产出确认卡。",
        handler=danger.test_workflow,
        args_schema={
            "type": "object",
            "properties": {
                "workflow_id": {"type": "integer"},
                "version_id": {"type": "integer"},
                "node_id": {"type": "integer"},
                "params": {"type": "object"},
            },
            "required": ["workflow_id", "version_id", "node_id"],
        },
    ),
    "publish_config": ToolSpec(
        name="publish_config",
        description="发布生成类型配置草稿（发布后新任务立即生效；管理员）。高危操作，产出确认卡。",
        handler=danger.publish_config,
        args_schema={
            "type": "object",
            "properties": {"type_id": {"type": "integer"}},
            "required": ["type_id"],
        },
        admin_only=True,
    ),
    "rollback_config": ToolSpec(
        name="rollback_config",
        description="把生成类型配置回滚到某个已发布版本（管理员）。高危操作，产出确认卡。",
        handler=danger.rollback_config,
        args_schema={
            "type": "object",
            "properties": {"type_id": {"type": "integer"}, "source_version_id": {"type": "integer"}},
            "required": ["type_id", "source_version_id"],
        },
        admin_only=True,
    ),
    "toggle_provider": ToolSpec(
        name="toggle_provider",
        description="启用/停用图片服务商（影响改图路径可用性；管理员）。高危操作，产出确认卡。",
        handler=danger.toggle_provider,
        args_schema={
            "type": "object",
            "properties": {"provider_id": {"type": "integer"}, "enabled": {"type": "boolean"}},
            "required": ["provider_id", "enabled"],
        },
        admin_only=True,
    ),
    "edit_config_draft": ToolSpec(
        name="edit_config_draft",
        description="修改生成类型配置草稿（写草稿不立即生效；发布需另走 publish_config；管理员）。高危操作，产出确认卡。",
        handler=danger.edit_config_draft,
        args_schema={
            "type": "object",
            "properties": {"type_id": {"type": "integer"}, "config": {"type": "object"}},
            "required": ["type_id", "config"],
        },
        admin_only=True,
    ),
    "edit_settings": ToolSpec(
        name="edit_settings",
        description="更新系统设置（仅白名单键 select_options.*/ui.*/assistant.*；密钥类键拒绝；管理员）。高危操作，产出确认卡。",
        handler=danger.edit_settings,
        args_schema={
            "type": "object",
            "properties": {"key": {"type": "string"}, "value": {}},
            "required": ["key"],
        },
        admin_only=True,
    ),
}


# --------------------------------------------------------------- Admin（仅管理员注册；提案/只读）

ADMIN_TOOLS: dict[str, ToolSpec] = {
    "list_users": ToolSpec(
        name="list_users",
        description="查询用户列表（id/角色/状态，前 20 个；管理员）。",
        handler=danger.list_users,
        args_schema={},
        admin_only=True,
    ),
    "save_user": ToolSpec(
        name="save_user",
        description="修改用户角色或启停状态（助手不支持创建用户与改密码）。高危操作，产出确认卡。",
        handler=danger.save_user,
        args_schema={
            "type": "object",
            "properties": {
                "user_id": {"type": "integer"},
                "username": {"type": "string"},
                "role": {"type": "string", "enum": ["user", "admin"]},
                "status": {"type": "string", "enum": ["active", "disabled"]},
            },
        },
        admin_only=True,
    ),
    "search_audit_logs": ToolSpec(
        name="search_audit_logs",
        description="检索审计日志（操作/用户/时间过滤，≤10 条；管理员）。",
        handler=danger.search_audit_logs,
        args_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string"},
                "user_id": {"type": "integer"},
                "since_days": {"type": "integer"},
                "limit": {"type": "integer", "maximum": 10},
            },
        },
        admin_only=True,
    ),
    "resubmit_task": ToolSpec(
        name="resubmit_task",
        description="把失败/已取消任务重新提交调度（管理员补偿手段）。高危操作，产出确认卡。",
        handler=danger.resubmit_task,
        args_schema={
            "type": "object",
            "properties": {"task_id": {"type": "integer"}},
            "required": ["task_id"],
        },
        admin_only=True,
    ),
    "list_providers": ToolSpec(
        name="list_providers",
        description="查询文本 AI 供应商清单（名称/模型/启用状态，无密钥；管理员）。",
        handler=danger.list_providers,
        args_schema={},
        admin_only=True,
    ),
}


def tool_names_for_role(role: str, tools_level: str = "l1") -> list[str]:
    return [t.name for t in tool_specs_for_role(role, tools_level)]


def dispatch(db: Session, user: Any, name: str, args: dict) -> dict:
    """执行一个工具；任何异常折叠为结构化错误（docs/v4 §5.6 失败自愈）。"""
    spec = (
        L0_TOOLS.get(name)
        or L1_TOOLS.get(name)
        or L2_TOOLS.get(name)
        or L3_TOOLS.get(name)
        or ADMIN_TOOLS.get(name)
    )
    if spec is None:
        return {"ok": False, "code": "unknown_tool", "message": f"未知工具：{name}"}
    if spec.admin_only and getattr(user, "role", "") != "admin":
        return {"ok": False, "code": "forbidden", "message": "该工具需要管理员权限"}
    if not isinstance(args, dict):
        args = {}
    handler = _effective_plan_handler() if name == "draft_plan" else spec.handler
    try:
        return handler(db, user, args)
    except Exception as exc:  # noqa: BLE001 — 统一错误信封
        logger.warning("assistant tool %s failed: %s", name, exc)
        return {"ok": False, "code": "tool_error", "message": f"工具执行失败：{exc}"}
