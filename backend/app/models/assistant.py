"""AI 助手（Iris）：会话、消息、动作提案、计划单与用量模型。

V4.1 系统执行智能体骨架（docs/v4-ai-assistant-product-plan.md §5.3）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class AssistantConversation(Base, TimestampMixin):
    """一次多轮会话；用户维度隔离。"""

    __tablename__ = "assistant_conversations"
    __table_args__ = (Index("ix_assistant_conversations_user_updated", "owner_id", "updated_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)  # active | closed
    last_message_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AssistantMessage(Base, TimestampMixin):
    """会话内消息；meta 保存路由、trace_id 等注入上下文，content 卡片为展示结构。"""

    __tablename__ = "assistant_messages"
    __table_args__ = (Index("ix_assistant_messages_conversation", "conversation_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("assistant_conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user | assistant | system
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    meta_json: Mapped[dict[str, Any]] = mapped_column("meta", JSON, default=dict, nullable=False)


class AssistantAction(Base, TimestampMixin):
    """两阶段确认的写操作提案；执行前持久化，供幂等与撤销审计。"""

    __tablename__ = "assistant_actions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_assistant_action_idempotency"),
        Index("ix_assistant_actions_status", "status", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("assistant_conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    message_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("assistant_messages.id", ondelete="SET NULL"), nullable=True
    )
    owner_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_step_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("assistant_plan_steps.id", ondelete="SET NULL"), nullable=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    result: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)  # pending|confirmed|rejected|expired|failed
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AssistantPlanRun(Base, TimestampMixin):
    """计划单：一次多步自主执行。用户批准后由服务端执行器逐步推进。"""

    __tablename__ = "assistant_plan_runs"
    __table_args__ = (Index("ix_assistant_plan_runs_owner_status", "owner_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("assistant_conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="draft", nullable=False)
    # draft | awaiting_approval | running | paused | done | failed | cancelled
    current_step: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_policy: Mapped[str] = mapped_column(String(16), default="stop", nullable=False)  # stop | skip | retry2
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AssistantPlanStep(Base, TimestampMixin):
    """计划单步骤的执行台账；run_id 冗余便于直接查询某次执行的步骤序列。"""

    __tablename__ = "assistant_plan_steps"
    __table_args__ = (Index("ix_assistant_plan_steps_run", "run_id", "step_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("assistant_plan_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_no: Mapped[int] = mapped_column(Integer, nullable=False)
    step_type: Mapped[str] = mapped_column(String(16), nullable=False)  # read | act | wait | deliver
    tool: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    title: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    args: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    depends_on: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)  # pending|running|done|failed|skipped|cancelled
    result: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AssistantUsage(Base, TimestampMixin):
    """配额与观测账本：一轮对话 = 一条记录（轮次与 token 按天/小时聚合查询）。"""

    __tablename__ = "assistant_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("assistant_conversations.id", ondelete="SET NULL"), nullable=True
    )
    turn_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    plan_run_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("assistant_plan_runs.id", ondelete="SET NULL"), nullable=True
    )
