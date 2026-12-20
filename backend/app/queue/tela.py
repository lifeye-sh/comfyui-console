"""One serial lane per Tela station. Only reads and downloads may be retried."""
import asyncio
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.models import Task, TaskResource
from app.services.tela_service import (Studio, TelaError, artifact_kind, generation_params,
                                       slot_name, submission, validate_task)

logger = logging.getLogger(__name__)


def schedule(dispatcher, db):
    jobs = dispatcher._tela_jobs
    for key, job in list(jobs.items()):
        if job.done():
            if not job.cancelled() and job.exception():
                logger.error("Tela worker failed for station %s", key)
            del jobs[key]
    tasks = db.query(Task).filter(Task.status.in_(["PENDING", "DISPATCHING", "QUEUED", "RUNNING"])).order_by(
        (Task.status == "PENDING"), Task.priority.desc(), Task.id)
    for task in tasks:
        params = task.params or {}
        if params.get("__execution_provider") != "tela":
            continue
        key = params.get("__provider_config_id")
        if type(key) is not int:
            key = 0
        if key not in jobs:
            jobs[key] = asyncio.create_task(execute(dispatcher, task.id))


async def read_remote(fn, *args, **kwargs):
    for delay in (1, 3, 6, 12, None):
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except httpx.TransportError:
            if delay is None:
                raise
            await asyncio.sleep(delay)


def rendering_progress(text, status):
    # Studio reports either percentages or sample counts. Reserve completion for archival.
    percent = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", text)
    if percent:
        return min(99, int(float(percent[1])))
    step = re.search(r"\bstep\s+(\d{1,6})\s*/\s*(\d{1,6})", text, re.I)
    if step and int(step[2]):
        return min(99, max(5, 100 * int(step[1]) // int(step[2])))
    return 5 if status == "RUNNING" else 2


async def execute(dispatcher, task_id):
    with dispatcher._session_factory() as db:
        task = db.get(Task, task_id)
        if not task or task.status not in ("PENDING", "DISPATCHING", "QUEUED", "RUNNING"):
            return
        owner = task.user_id
        remote = task.prompt_id
        submitting = False

        async def publish(event, progress, **payload):
            await dispatcher._publish(task_id, event, progress, payload, owner_id=owner)

        async def stopped():
            db.refresh(task)
            status = task.status
            db.rollback()
            if status == "CANCELLED" and remote:
                try:
                    await asyncio.to_thread(client.call, "cancel_task", task_id=remote)
                except (httpx.HTTPError, TelaError):
                    logger.warning("Unable to confirm remote cancellation for task %s", task_id)
            return status not in ("DISPATCHING", "QUEUED", "RUNNING")

        try:
            station, inputs = validate_task(db, task)
            client = Studio(station)
            mode = task.params.get("mode", "i2v")
            kind = artifact_kind(mode)
            params = generation_params(task.params)
            if not remote:
                if task.status != "PENDING":
                    raise TelaError("上次提交结果未知，请先在 Tela 核对，避免重复生成")
                files = [(r.storage_key, Path(r.filename).suffix.lower()) for r in inputs]
                task.status = "DISPATCHING"
                task.started_at = datetime.now(timezone.utc)
                if not db.query(TaskResource).filter_by(task_id=task_id, role="input").first():
                    for i, item in enumerate(inputs):
                        slot = slot_name(mode, i)
                        db.add(TaskResource(task_id=task_id, resource_id=item.id, role="input", slot_key=slot))
                db.commit()
                await publish("status", 1, status="DISPATCHING", provider="tela")
                from app.services.prompt_assist_service import apply_task_prompt_assist, has_pending_prompt_assist
                if has_pending_prompt_assist(task.params):
                    await asyncio.to_thread(
                        apply_task_prompt_assist,
                        db,
                        task,
                        execution_provider="tela",
                        tela_inputs=inputs,
                        prompt_key="prompt",
                    )
                    params = generation_params(task.params)
                model = params.get("swap_engine") or params.get("checkpoint", "auto")
                model_options = await asyncio.to_thread(client.choose_model, model, mode, params.get("lora", "auto"))
                media = []
                for key, suffix in files:
                    if await stopped():
                        return
                    media.append(await asyncio.to_thread(client.upload, key, suffix))
                params.update(model_options)
                if await stopped():
                    return
                submitting = True
                if kind == "swap":
                    params["custom_prompt"] = params.pop("prompt")
                result = await asyncio.to_thread(client.call, "submit_" + kind, **submission(mode, media), **params)
                remote = result["task_ids"][0]
                if not isinstance(remote, str) or not 0 < len(remote) <= 128:
                    raise TelaError("未返回有效的 Tela 任务编号")
                if await stopped():
                    return
                task.params = {**task.params, **model_options}
                task.prompt_id, task.status = remote, "QUEUED"
                db.commit()
                submitting = False
                await publish("status", 2, status="QUEUED", provider="tela")
            elif task.status == "PENDING":
                task.status = "QUEUED"
                db.commit()
            last = None
            while not await stopped():
                item = await read_remote(client.call, "get_task_status", task_id=remote)
                if await stopped():
                    return
                state = item.get("status")
                if state == "done":
                    break
                if state in ("canceled", "cancelled"):
                    task.status = "CANCELLED"
                    task.finished_at = datetime.now(timezone.utc)
                    db.commit()
                    await publish("failed", 0, error="Tela 已取消")
                    return
                if state not in ("pending", "queued", "running", "active"):
                    reason = str(item.get("error") or "")
                    if "LoRA" in reason and "FL2VA" in reason:
                        raise TelaError("底座与 LoRA 不兼容，请选择独立 FL2VA 模型后重新生成")
                    if "显存" in reason or "out of memory" in reason.lower():
                        raise TelaError("工作站显存不足，请降低分辨率或缩短时长后重新生成")
                    raise TelaError("Tela 任务未成功，请在工作站查看详情")
                status = "RUNNING" if state in ("running", "active") else "QUEUED"
                progress = rendering_progress(str(item.get("progress_text", "")), status)
                if last and last[0] == status:
                    progress = max(last[1], progress)
                if last != (status, progress):
                    task.status = status
                    db.commit()
                    await publish("status", progress, status=status, provider="tela")
                    last = (status, progress)
                await asyncio.sleep(3)
            else:
                return
            path = item.get("artifact_path")
            if not isinstance(path, str) or not path.startswith(f"/artifacts/{kind}/"):
                raise TelaError("工作站返回的产物与任务类型不符")
            data = await read_remote(client.download, path)
            if await stopped():
                return
            db.refresh(task, with_for_update=True)
            if task.status not in ("RUNNING", "QUEUED", "DISPATCHING"):
                return
            ext = "mp4"
            if kind == "image":
                ext = "png" if data.startswith(b"\x89PNG") else "webp" if data.startswith(b"RIFF") else "jpg"
            dispatcher._archive_output(db, task, f"tela_{task_id}.{ext}", "image" if kind == "image" else "video", data)
            task.status, task.error = "SUCCESS", None
            task.finished_at = datetime.now(timezone.utc)
            db.commit()
        except Exception as exc:
            db.rollback()
            db.refresh(task)
            if task.status in ("SUCCESS", "CANCELLED"):
                return
            from app.services.prompt_assist_service import PromptAssistError
            if submitting:
                message = "提交结果未知，请在 Tela 核对后再决定是否重新生成"
            elif isinstance(exc, (TelaError, PromptAssistError)):
                message = str(exc)
            else:
                message = "Tela 请求或产物归档失败，请检查服务和网络"
            logger.warning("Tela task %s failed (%s)", task_id, type(exc).__name__)
            task.status, task.error = "FAILED", message
            task.finished_at = datetime.now(timezone.utc)
            db.commit()
            await publish("failed", 0, error=message)
            return
        await publish("completed", 100, status="SUCCESS", provider="tela")
        dispatcher._completed += 1
