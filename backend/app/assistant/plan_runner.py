"""计划单执行器（A-21）——docs/v4 §5.6【计划执行器 run_plan】。

- 同步推进（每步 ≤ wait 步的 20s 对账节奏），由 BackgroundTasks 调用；
- read：直接调工具 handler，结果 ≤2KB 存 step.result；
- act：经 actions.create_action 产出 pending 提案（plan_step_id 关联），
  D 期默认 per_step 人审（计划批准 ≠ 免确认）；批量免确认留 E 期开关；
- wait：对账 wait_task_ids 至终态（成功/失败/取消），间隔 20s，
  总时长上限 settings.assistant_plan_wait_timeout_min（默认 15，红线 30min 上限交给配置）；
- deliver：汇总前序产物（task_ids / resource_ids / 文本）；
- 失败策略：stop（默认，run→failed）/ skip（记 skipped 继续）/ retry2（只读重试 2 次）；
- pause：每步结束检查 run.status（用户暂停 → 退出循环，挂起等待 resume）。
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    AssistantAction,
    AssistantPlanRun,
    AssistantPlanStep,
    Task,
)
from app.assistant import actions as actions_svc
from app.assistant import plans as plans_svc
from app.assistant.tools import registry
from app.core.events import publish_assistant_event_sync

logger = logging.getLogger(__name__)


def _emit_plan_update(db: Session, run: AssistantPlanRun) -> None:
    """向前端推送 Plan 最新状态与步骤快照（WS assistant.plan_updated）。"""
    try:
        steps_view = plans_svc.run_steps_view(db, run.id)
        publish_assistant_event_sync(
            run.owner_id,
            "plan_updated",
            {
                "plan_id": run.id,
                "conversation_id": run.conversation_id,
                "goal": run.goal,
                "status": run.status,
                "current_step": run.current_step,
                "failure_policy": run.failure_policy,
                "steps": steps_view,
            },
        )
    except Exception:  # noqa: BLE001
        pass

_POLL_INTERVAL_SECONDS = 20
_MAX_RESULT_BYTES = 2048
_TERMINAL_OK = {"succeeded", "completed", "success"}
_TERMINAL_BAD = {"failed", "cancelled"}
_ACTIVE = {"PENDING", "DISPATCHING", "QUEUED", "RUNNING", "FINALIZING"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _clip(obj: Any, cap: int = _MAX_RESULT_BYTES) -> dict[str, Any]:
    """结果截断（≤2KB；与工具预算一致）。"""
    import json

    try:
        raw = json.dumps(obj, ensure_ascii=False)
        if len(raw.encode("utf-8")) <= cap:
            return obj if isinstance(obj, dict) else {"data": obj}
    except (TypeError, ValueError):
        pass
    return {"truncated": True}


def _resolve_placeholders(args: dict[str, Any], step_results: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """把 {{stepN.result}} / {{stepN.result.x.y}} 替换为真实值（服务端替换，模型不接触中间大 JSON）。"""
    import json
    import re

    pattern = re.compile(r"\{\{\s*step(\d+)\.result((?:\.[\w\u4e00-\u9fff-]+)*)\s*\}\}")

    def lookup(ref_no: int, path: str) -> Any:
        base = step_results.get(ref_no)
        if base is None:
            return None
        cur: Any = base.get("value") if isinstance(base, dict) else base
        for part in [p for p in path.split(".") if p]:
            if isinstance(cur, dict):
                cur = cur.get(part)
            elif isinstance(cur, list):
                try:
                    cur = cur[int(part)]
                except (ValueError, IndexError):
                    return None
            else:
                return None
        return cur

    def walk(node: Any) -> Any:
        if isinstance(node, str):
            def sub(m: "re.Match[str]") -> str:
                val = lookup(int(m.group(1)), m.group(2) or "")
                return val if isinstance(val, str) else (json.dumps(val, ensure_ascii=False) if val is not None else m.group(0))

            out = pattern.sub(sub, node)
            # 整串就是一个数字/整型占位符 → 还原类型
            m = pattern.fullmatch(node)
            if m:
                val = lookup(int(m.group(1)), m.group(2) or "")
                return val if val is not None else out
            return out
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(args)


def run_plan(db: Session, run_id: int) -> None:
    """执行器主循环（BackgroundTasks 调用；每步独立小事务）。"""
    run = db.get(AssistantPlanRun, run_id)
    if run is None:
        return
    user = _owner_proxy(db, run.owner_id)
    step_results: dict[int, dict[str, Any]] = {}  # step_no -> {"value": ...}
    # 恢复执行时回填已完成步骤的产物，确保 {{stepN.result}} 在暂停/确认恢复后依然有效
    done_steps = (
        db.query(AssistantPlanStep)
        .filter(AssistantPlanStep.run_id == run.id, AssistantPlanStep.status == "done")
        .order_by(AssistantPlanStep.step_no.asc())
        .all()
    )
    for done_row in done_steps:
        if done_row.result is not None:
            step_results[done_row.step_no] = (
                done_row.result if isinstance(done_row.result, dict) and "value" in done_row.result else {"value": done_row.result}
            )

    # 恢复：从 current_step 继续（首次为 0 → 步骤 1）
    while run.current_step < len(run.steps or []):
        # 用户暂停/取消检查
        db.refresh(run)
        if run.status != "running":
            logger.info("plan %s suspended at step %s (status=%s)", run.id, run.current_step, run.status)
            return

        plan_step = run.steps[run.current_step] or {}
        row = (
            db.query(AssistantPlanStep)
            .filter(AssistantPlanStep.run_id == run.id, AssistantPlanStep.step_no == run.current_step + 1)
            .first()
        )
        if row is None:  # 旧 run 无台账行：补一行保持审计完整
            row = AssistantPlanStep(
                run_id=run.id,
                step_no=run.current_step + 1,
                step_type=str(plan_step.get("step_type") or "read"),
                tool=plan_step.get("tool"),
                title=str(plan_step.get("title") or ""),
                args=plan_step.get("args") or {},
                depends_on=plan_step.get("depends_on") or [],
            )
            db.add(row)
            db.commit()

        row.status = "running"
        row.started_at = _now()
        db.commit()
        _emit_plan_update(db, run)

        ok: bool
        value: Any = None
        error: str | None = None
        try:
            ok, value, error = _exec_step(db, run, row, plan_step, user, step_results)
        except plans_svc.PlanError as exc:
            ok, value, error = False, None, str(exc)
        except Exception as exc:  # noqa: BLE001 — 执行器任何异常折叠成步骤失败
            ok, value, error = False, None, f"步骤执行异常：{exc}"
            logger.warning("plan %s step %s crashed: %s", run.id, row.step_no, exc)

        if error == "__await_confirm__":
            # act 步挂起：提案待确认。row.status 已在 _exec_step 内置 awaiting_confirmation，
            # run.status=paused；current_step 不推进，resume 后重跑本步取确认结果。
            db.commit()
            _emit_plan_update(db, run)
            logger.info("plan %s step %s awaiting confirmation", run.id, row.step_no)
            return

        if error == "__paused__":
            row.status = "pending"
            db.commit()
            _emit_plan_update(db, run)
            logger.info("plan %s step %s paused during wait", run.id, row.step_no)
            return

        row.finished_at = _now()
        if ok:
            row.status = "done"
            row.result = {"value": _clip(value)} if value is not None else None
            if value is not None:
                step_results[row.step_no] = {"value": value}
            db.commit()
            run.current_step = row.step_no  # 指向下一待执行步（0-based index = step_no）
            db.commit()
            _emit_plan_update(db, run)
            continue

        # 失败：按 failure_policy
        row.status = "failed"
        row.result = {"error": error or "步骤失败"}
        db.commit()
        policy = run.failure_policy or "stop"
        if policy == "stop":
            run.status = "failed"
            run.finished_at = _now()
            db.commit()
            _emit_plan_update(db, run)
            return
        if policy == "skip":
            row.status = "skipped" if error == "__skip__" else "failed"
            db.commit()
            run.current_step = row.step_no
            db.commit()
            _emit_plan_update(db, run)
            continue
        # retry2：只读自动重试（已含在 _exec_step 循环里）；落地为失败
        run.status = "failed"
        run.finished_at = _now()
        db.commit()
        _emit_plan_update(db, run)
        return

    # 全部步完成 → 清尾
    _finish_plan(db, run, step_results)
    _emit_plan_update(db, run)


def _exec_step(
    db: Session,
    run: AssistantPlanRun,
    row: AssistantPlanStep,
    plan_step: dict[str, Any],
    user: Any,
    step_results: dict[int, dict[str, Any]],
) -> tuple[bool, Any, str | None]:
    stype = row.step_type
    raw_args = dict(plan_step.get("args") or {})
    args = _resolve_placeholders(raw_args, step_results) if step_results else raw_args

    if stype == "deliver":
        return True, _summarize_deliver(db, run, step_results), None

    if stype == "read":
        attempts = 2 if (run.failure_policy or "stop") == "retry2" else 1
        for i in range(attempts):
            result = registry.dispatch(db, user, row.tool or "", args)
            if isinstance(result, dict) and result.get("ok"):
                return True, result, None
            error = str((result or {}).get("message") or "只读步骤失败")
            if i + 1 < attempts:
                continue
        return False, None, error

    if stype == "act":
        # 服务端重建 draft 校验结果（与 confirm_action 链一致）
        result = registry.dispatch(db, user, "draft_generation", args)
        if not isinstance(result, dict) or not result.get("ok"):
            return False, None, str((result or {}).get("message") or "生成提案无效")
        # 幂等：同 run+step 重放不重复建提案
        idem = actions_svc.action_idempotency_key(
            run.conversation_id, None, "submit_generation", {"draft": args, "plan": run.id, "step": row.step_no}
        )
        existing = db.query(AssistantAction).filter(AssistantAction.idempotency_key == idem).first()
        if existing is None:
            new_action = actions_svc.create_action(
                db,
                conversation_id=run.conversation_id,
                message_id=None,
                owner_id=run.owner_id,
                action_type="submit_generation",
                payload={"draft": args, "result": result},
                idempotency_key=idem,
            )
            db.flush()
            row.status = "awaiting_confirmation"
            row.result = {"awaiting_confirmation": True, "action_id": new_action.id}
            db.commit()
            # D 期红线：per_step 人审。提案已建，本步暂停，等待 confirm 后 resume。
            run.status = "paused"
            db.commit()
            return False, {"awaiting_confirmation": True, "action_id": new_action.id}, "__await_confirm__"
        if existing.status == "confirmed" and existing.result:
            return True, existing.result, None
        if existing.status == "rejected":
            return False, None, "提案已被取消"
        # pending/其余：保持等待
        row.status = "awaiting_confirmation"
        row.result = {"awaiting_confirmation": True, "action_id": existing.id}
        db.commit()
        run.status = "paused"
        db.commit()
        return False, {"awaiting_confirmation": True, "action_id": existing.id}, "__await_confirm__"

    if stype == "wait":
        return _exec_wait(db, run, row, args)

    return False, None, f"未知步骤类型：{stype}"


def _exec_wait(db: Session, run: AssistantPlanRun, row: AssistantPlanStep, args: dict[str, Any]) -> tuple[bool, Any, str | None]:
    """对账任务列表至终态；每轮分段短睡以快速响应暂停/取消；超时上限 settings.assistant_plan_wait_timeout_min。"""
    ids_raw = args.get("wait_task_ids") or []
    ids: list[int] = []
    for v in ids_raw:
        try:
            ids.append(int(v))
        except (TypeError, ValueError):
            continue
    if not ids:
        # 退化：引用前置 act 步产出的任务（args 未填时自动从 results 找 task_ids）
        return False, None, "wait 步骤缺少 wait_task_ids（前置步骤未产生任务）"

    deadline_minutes = min(30, max(1, int(settings.assistant_plan_wait_timeout_min)))
    deadline = _now() + timedelta(minutes=deadline_minutes)
    while True:
        db.expire_all()
        fresh_run = db.get(AssistantPlanRun, run.id)
        if fresh_run is not None and fresh_run.status != "running":
            return False, None, "__paused__"
        rows = db.query(Task).filter(Task.id.in_(ids)).all()
        if len(rows) >= len(ids) and all(r.status in (_TERMINAL_OK | _TERMINAL_BAD) for r in rows):
            bad = [r.id for r in rows if r.status in _TERMINAL_BAD]
            summary = {str(r.id): {"status": r.status, "progress": (r.params or {}).get("__progress__")} for r in rows}
            if bad:
                return False, summary, f"任务 {','.join(str(b) for b in bad)} 未成功"
            return True, summary, None
        if _now() >= deadline:
            return False, None, f"等待超时（>{deadline_minutes} 分钟），任务仍在执行"
        remaining = _POLL_INTERVAL_SECONDS
        while remaining > 0:
            slice_sec = min(2.0, float(remaining))
            # 睡眠前结束只读事务归还数据库连接池，避免长达 15~30 分钟的 idle in transaction
            db.rollback()
            time.sleep(slice_sec)
            remaining -= slice_sec
            db.expire_all()
            fresh_run = db.get(AssistantPlanRun, run.id)
            if fresh_run is not None and fresh_run.status != "running":
                return False, None, "__paused__"


def recover_orphaned_plans(db: Session) -> int:
    """服务启动时将遗留在 running 状态的僵尸计划安全置为 paused，便于用户恢复。"""
    orphans = db.query(AssistantPlanRun).filter(AssistantPlanRun.status == "running").all()
    if not orphans:
        return 0
    for run in orphans:
        run.status = "paused"
        db.query(AssistantPlanStep).filter(
            AssistantPlanStep.run_id == run.id,
            AssistantPlanStep.status == "running",
        ).update({"status": "pending"}, synchronize_session=False)
    db.commit()
    return len(orphans)


def _summarize_deliver(db: Session, run: AssistantPlanRun, step_results: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """汇总各步产物（task/resource/id 列表 + 文本产物）。"""
    items: list[dict[str, Any]] = []
    for no, wrapped in sorted(step_results.items()):
        val = wrapped.get("value") if isinstance(wrapped, dict) else wrapped
        if isinstance(val, dict) and "task_ids" in val:
            items.append({"step": no, "batch_id": val.get("batch_id"), "task_ids": val.get("task_ids")})
        elif isinstance(val, dict) and val.get("data"):
            items.append({"step": no, "summary": plans_svc._json_size(val) and json_text(val)})
        else:
            items.append({"step": no, "summary": json_text(val)})
    return {"items": items}


def json_text(val: Any) -> str:
    import json

    if val is None:
        return ""
    if isinstance(val, str):
        return val[:200]
    try:
        return json.dumps(val, ensure_ascii=False)[:200]
    except (TypeError, ValueError):
        return ""


def _finish_plan(db: Session, run: AssistantPlanRun, step_results: dict[int, dict[str, Any]]) -> None:
    db.refresh(run)
    if run.status == "running":
        run.status = "done"
        run.finished_at = _now()
        db.commit()


def _owner_proxy(db: Session, owner_id: int) -> Any:
    from app.models import User

    return db.get(User, owner_id)
