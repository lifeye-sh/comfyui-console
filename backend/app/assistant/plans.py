"""计划单 Plan Run：计划校验、建单与查询（docs/v4 §3.5 / §5.6 执行器）。

A-20 本文件：draft_plan/update_plan 入参校验（服务端为准）——
- 工具名必须在注册表中（draft 时刻按 owner 角色过滤，L3/admin 工具一律拒绝）；
- step_type 与工具级别匹配（read→L0；act 只允许 L1 写提案工具 draft_generation）；
- 依赖占位符 {{stepN.result}} 必须向前引用（N < 当前步号）；
- 单计划 ≤ settings.assistant_plan_max_steps（默认 8）。
- 建单：AssistantPlanRun(status=awaiting_approval) + AssistantPlanStep 逐行落库。

执行器在 A-21 plan_runner.py（read/act/wait/deliver 逐步推进）。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models import AssistantPlanRun, AssistantPlanStep, User
from app.assistant.tools import registry

STEP_TYPES = ("read", "act", "wait", "deliver")
VALID_RUN_STATUSES = {"draft", "awaiting_approval", "running", "paused", "done", "failed", "cancelled"}
_REF_RE = r"\{\{\s*step(\d+)\.result(\.[\w\u4e00-\u9fff\[\]'-]+)*\s*\}\}"
_MAX_TITLE = 80
_MAX_RISK = 200
_MAX_EXPECT = 160
_MAX_ARG_BYTES = 6144


class PlanError(Exception):
    """计划校验/操作失败的结构化异常（message 面向用户）。"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def max_steps() -> int:
    return max(1, int(settings.assistant_plan_max_steps))


# --------------------------------------------------------------- 入参模型

class PlanStepIn:
    """单步入参（手工校验，避免依赖 pydantic 的宽松 dict 语义）。"""

    __slots__ = ("step_type", "tool", "title", "args", "depends_on", "expect", "risk_note")

    def __init__(self, raw: dict[str, Any]) -> None:
        self.step_type = str(raw.get("step_type") or "").strip()
        self.tool = str(raw.get("tool") or "").strip() or None
        self.title = str(raw.get("title") or "")[:_MAX_TITLE]
        self.args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
        self.depends_on = raw.get("depends_on") if isinstance(raw.get("depends_on"), list) else []
        self.expect = str(raw.get("expect") or "")[:_MAX_EXPECT]
        self.risk_note = str(raw.get("risk_note") or "")[:_MAX_RISK]

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_type": self.step_type,
            "tool": self.tool,
            "title": self.title,
            "args": self.args,
            "depends_on": self.depends_on,
            "expect": self.expect,
            "risk_note": self.risk_note,
        }


# --------------------------------------------------------------- 校验

def _level_of(name: str) -> str | None:
    """返回工具所属级别；未注册返回 None。"""
    if name in registry.L0_TOOLS:
        return "L0"
    if name in registry.L1_TOOLS:
        return "L1"
    # L3/Admin 尚未在 D 期注册（E 期），这里显式拦截
    return None


def validate_plan_steps(raw_steps: list[Any], role: str = "user") -> list[dict[str, Any]]:
    """服务端全量校验步骤列表；任何违规抛 PlanError（docs/v4 §5.8 计划步骤越权）。"""
    if not isinstance(raw_steps, list) or not raw_steps:
        raise PlanError("计划至少需要 1 个步骤")
    if len(raw_steps) > max_steps():
        raise PlanError(f"单计划最多 {max_steps()} 步，建议拆分为多个计划")

    cleaned: list[dict[str, Any]] = []
    seen_types = set()
    for idx, raw in enumerate(raw_steps, start=1):
        if not isinstance(raw, dict):
            raise PlanError(f"步骤 {idx} 格式错误")
        spec = PlanStepIn(raw)
        if spec.step_type not in STEP_TYPES:
            raise PlanError(f"步骤 {idx}：step_type 必须是 {'/'.join(STEP_TYPES)} 之一")

        # deliver 步不调用工具；read/act/wait 必须有 tool
        if spec.step_type == "deliver":
            if spec.tool not in (None, ""):
                raise PlanError(f"步骤 {idx}：deliver 步骤不调用工具")
            spec.tool = None
        else:
            if not spec.tool:
                raise PlanError(f"步骤 {idx}：该步骤类型必须指定 tool")

        if spec.step_type in ("read", "wait"):
            level = _level_of(spec.tool)  # type: ignore[arg-type]
            if level != "L0":
                raise PlanError(f"步骤 {idx}：read/wait 步骤只能使用只读工具（{spec.tool} 不是已注册只读工具）")
        if spec.step_type == "act":
            level = _level_of(spec.tool)  # type: ignore[arg-type]
            if level != "L1":
                raise PlanError(
                    f"步骤 {idx}：act 步骤只能使用写提案工具（{spec.tool} 不在可提案清单）"
                )

        # 依赖：必须向前；引用步必须存在
        deps: list[int] = []
        for d in spec.depends_on:
            try:
                dn = int(d)
            except (TypeError, ValueError) as exc:
                raise PlanError(f"步骤 {idx}：depends_on 含非整数引用") from exc
            if dn >= idx:
                raise PlanError(f"步骤 {idx}：依赖 {{}} 必须向前引用更早的步骤".replace("{{}}", f"step{dn}"))
            deps.append(dn)

        # 占位符：args 中所有字符串里的 {{stepN.result}} 必须向前
        _scan_placeholders(idx, spec.args, idx)
        # wait 步带 wait_task_ids 占位符约束（后续由 runner 填充）
        if spec.step_type == "wait" and not (spec.args.get("wait_task_ids") or spec.args.get("placeholder")):
            # 允许空：runner 会让 wait 步引用前置 act 步产生的任务
            pass

        cleaned.append(spec.as_dict())
        seen_types.add(spec.step_type)

    if "deliver" not in seen_types:
        cleaned.append(
            {
                "step_type": "deliver",
                "tool": None,
                "title": "汇总结果",
                "args": {},
                "depends_on": [len(cleaned)],
                "expect": "",
                "risk_note": "",
            }
        )
    return cleaned


def _scan_placeholders(step_idx: int, obj: Any, cur_idx: int) -> None:
    """递归校验 args 里的 {{stepN.result}} 占位符：N 必须 < step_idx。"""
    import re

    if isinstance(obj, str):
        for m in re.finditer(r"\{\{\s*step(\d+)\.", obj):
            ref = int(m.group(1))
            if ref >= step_idx:
                raise PlanError(f"步骤 {step_idx}：占位符 step{ref}.result 必须引用更早的步骤")
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _scan_placeholders(step_idx, v, cur_idx)
    elif isinstance(obj, list):
        for v in obj:
            _scan_placeholders(step_idx, v, cur_idx)


# --------------------------------------------------------------- 建单/改单

def create_plan(
    db: Session,
    conversation_id: int,
    owner_id: int,
    goal: str,
    steps_raw: list[Any],
    failure_policy: str = "stop",
) -> AssistantPlanRun:
    """建计划单：校验→run(status=awaiting_approval)+steps 落库（不 commit，调用方负责）。"""
    role = "admin"
    user = db.get(User, owner_id)
    if user is not None:
        role = getattr(user, "role", "user")
    steps = validate_plan_steps(steps_raw, role=role)
    if failure_policy not in ("stop", "skip", "retry2"):
        failure_policy = "stop"
    run = AssistantPlanRun(
        conversation_id=conversation_id,
        owner_id=owner_id,
        goal=str(goal or "")[:2000],
        steps=steps,  # 服务端校验后的权威步骤快照
        status="awaiting_approval",
        failure_policy=failure_policy,
    )
    db.add(run)
    db.flush()
    for no, step in enumerate(steps, start=1):
        db.add(
            AssistantPlanStep(
                run_id=run.id,
                step_no=no,
                step_type=step["step_type"],
                tool=step["tool"],
                title=step.get("title") or "",
                args=step.get("args") or {},
                depends_on=step.get("depends_on") or [],
                status="pending",
            )
        )
    db.flush()
    return run


def update_plan(
    db: Session,
    run: AssistantPlanRun,
    steps_raw: list[Any],
    failure_policy: str | None = None,
) -> AssistantPlanRun:
    """用户改步骤后重校验（仅 awaiting_approval/draft 可改；docs/v4 §3.5）。"""
    if run.status not in ("draft", "awaiting_approval"):
        raise PlanError("计划已开始执行或已结束，不能再修改")
    steps = validate_plan_steps(steps_raw)
    run.steps = steps
    if failure_policy in ("stop", "skip", "retry2"):
        run.failure_policy = failure_policy
    # 重建步骤台账
    for old in db.query(AssistantPlanStep).filter(AssistantPlanStep.run_id == run.id).all():
        db.delete(old)
    db.flush()
    for no, step in enumerate(steps, start=1):
        db.add(
            AssistantPlanStep(
                run_id=run.id,
                step_no=no,
                step_type=step["step_type"],
                tool=step["tool"],
                title=step.get("title") or "",
                args=step.get("args") or {},
                depends_on=step.get("depends_on") or [],
                status="pending",
            )
        )
    db.flush()
    return run


def get_own_run(db: Session, run_id: int, user: Any) -> AssistantPlanRun:
    run = db.get(AssistantPlanRun, run_id)
    if run is None or run.owner_id != user.id:
        raise PlanError("计划不存在")
    return run


def run_steps_view(db: Session, run_id: int) -> list[dict[str, Any]]:
    """步骤台账视图（run.steps 快照 + 每步实时 status/result）。"""
    rows = (
        db.query(AssistantPlanStep)
        .filter(AssistantPlanStep.run_id == run_id)
        .order_by(AssistantPlanStep.step_no)
        .all()
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "step_no": row.step_no,
                "step_type": row.step_type,
                "tool": row.tool,
                "title": row.title,
                "args": row.args or {},
                "depends_on": row.depends_on or [],
                "status": row.status,
                "result": row.result if (row.result is not None and _json_size(row.result) <= 6144) else _clip_result(row.result),
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "finished_at": row.finished_at.isoformat() if row.finished_at else None,
            }
        )
    return out


def _clip_result(result: dict[str, Any] | None) -> dict[str, Any] | None:
    if not result:
        return None
    return {"truncated": True}


def _json_size(obj: Any) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False))
    except (TypeError, ValueError):
        return 1 << 30


# --------------------------------------------------------------- 生命周期

def _plan_wait_deadline(run: AssistantPlanRun) -> datetime:
    minutes = max(1, int(settings.assistant_plan_wait_timeout_min))
    return _now() + timedelta(minutes=minutes)


def transition(db: Session, run: AssistantPlanRun, status: str, user: Any) -> AssistantPlanRun:
    """状态迁移：approve(→running 交执行器)/pause/resume/cancel。"""
    if run.owner_id != getattr(user, "id", None):
        raise PlanError("计划不存在")
    if status == "approve":
        if run.status != "awaiting_approval":
            raise PlanError("计划当前状态不能开始执行")
        run.status = "running"
        run.started_at = _now()
    elif status == "pause":
        if run.status != "running":
            raise PlanError("只有执行中的计划可以暂停")
        run.status = "paused"
    elif status == "resume":
        if run.status != "paused":
            raise PlanError("只有已暂停的计划可以恢复")
        run.status = "running"
    elif status == "cancel":
        if run.status in ("done", "failed", "cancelled"):
            raise PlanError("计划已结束")
        run.status = "cancelled"
        run.finished_at = _now()
    else:
        raise PlanError(f"未知操作：{status}")
    db.commit()
    return run
