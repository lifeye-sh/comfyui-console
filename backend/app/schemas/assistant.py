"""AI 助手 V2 API schemas（A 期骨架：会话与消息最小面）。"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class ConversationCreateIn(BaseModel):
    title: str = Field(default="", max_length=128)


class ConversationOut(BaseModel):
    id: int
    title: str
    status: str
    last_message_at: Optional[Any] = None
    created_at: Any = None
    updated_at: Any = None

    class Config:
        from_attributes = True


class MessageOut(BaseModel):
    id: int
    role: str
    content: str
    meta: dict[str, Any] = Field(default_factory=dict)
    created_at: Any = None

    class Config:
        from_attributes = True
        populate_by_name = True


class MetaOut(BaseModel):
    enabled: bool
    tools_level: str
    plan_max_steps: int
    plan_wait_timeout_min: int
    rate_limit_per_hour: int = 0


class UsageOut(BaseModel):
    turns_used: int
    limit_per_hour: int
    window: str = "rolling_1h"


class ToolResult(BaseModel):
    """工具执行结果统一信封（docs/v4 §5.6：结构化错误 + 预算内数据）。"""

    ok: bool
    total: Optional[int] = None
    truncated: bool = False
    code: Optional[str] = None
    message: Optional[str] = None
    data: Any = None


# ------------------------------------------------------- C 期：生成闭环

class GenerationDraftIn(BaseModel):
    """draft_generation 工具入参（附录 A schema；LLM 产出后由 registry 传入）。"""

    code: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    inputs: dict[str, list[int]] = Field(default_factory=dict)
    count: int = Field(default=1, ge=1, le=8)
    name: str = Field(default="", max_length=100)
    execution: Optional[str] = Field(default=None, pattern="^(comfyui|gemini_image)$")
    workflow_version_id: Optional[int] = None


class GenerationDraftOut(BaseModel):
    """draft 校验结果：missing 列表 + 规范化预览 + 执行路径（不创建任务）。"""

    ok: bool
    type_id: Optional[int] = None
    type_code: str = ""
    type_name: str = ""
    execution: str = "comfyui"
    count: int = 1
    normalized_params: dict[str, Any] = Field(default_factory=dict)
    slots: dict[str, list[int]] = Field(default_factory=dict)
    missing: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ActionOut(BaseModel):
    """两阶段确认动作（docs/v4 §4.4 确认卡数据源）。"""

    id: int
    action_type: str
    status: str
    payload: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    expires_at: Any = None
    result: Optional[dict[str, Any]] = None
    created_at: Any = None

    class Config:
        from_attributes = True
        populate_by_name = True


class ActionConfirmOut(BaseModel):
    """confirm 成功返回（docs/v4 §5.4：{batch_id, task_ids}）。"""

    batch_id: int
    task_ids: list[int] = Field(default_factory=list)


class ActionCancelOut(BaseModel):
    status: str


# ------------------------------------------------------- D 期：计划单 Plan Run

class PlanStepOut(BaseModel):
    step_no: int
    step_type: str
    tool: Optional[str] = None
    title: str = ""
    args: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[int] = Field(default_factory=list)
    status: str = "pending"
    result: Optional[dict[str, Any]] = None
    started_at: Any = None
    finished_at: Any = None


class PlanRunOut(BaseModel):
    """计划单（docs/v4 §3.5 计划卡数据源）。"""

    id: int
    conversation_id: Optional[int] = None
    goal: str = ""
    status: str
    current_step: int = 0
    failure_policy: str = "stop"
    steps: list[PlanStepOut] = Field(default_factory=list)
    started_at: Any = None
    finished_at: Any = None
    created_at: Any = None

    class Config:
        from_attributes = True


class PlanActionOut(BaseModel):
    """start/pause/resume/cancel 响应。"""

    id: int
    status: str


class PlanCreateOut(BaseModel):
    """draft_plan 工具返回（计划卡渲染数据）。"""

    plan_id: int
    status: str
    steps: list[PlanStepOut] = Field(default_factory=list)
    message: str = ""
