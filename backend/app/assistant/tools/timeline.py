"""AI 助手自由画布视频剪辑时间轴协同工具集（Phase 3）。

- L0 只读：get_timeline_state（读取当前画布激活时间轴的全部镜头、时长、转场、音轨、字幕与渲染状态）；
- L1 前端桥接：timeline_add_clips / timeline_edit_clips / timeline_upsert_subtitles
  通过返回 timeline_op 字段，由 SSE 直接推送前端 useTimelineStore 撤销栈执行；
- L2 确认卡：timeline_clear / timeline_start_render 必须经由两阶段确认卡批准后执行。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import AssistantAction, FreeCanvasNode, FreeCanvasTimelineRender, Resource
from app.short_drama import free_canvas_service as canvas_svc
from app.short_drama import free_canvas_timeline as tl_svc


def _resolve_board_and_timeline(db: Session, user_id: int, args: dict[str, Any]):
    raw_bid = args.get("board_id")
    if raw_bid:
        board = canvas_svc.get_board(db, user_id, int(raw_bid))
    else:
        boards = canvas_svc.list_boards(db, user_id)
        if not boards:
            return None, None, []
        board = canvas_svc.get_board(db, user_id, boards[0].id)

    timelines = tl_svc.list_timelines(db, user_id, board.id)
    raw_tid = args.get("timeline_id")
    if raw_tid:
        target = tl_svc.get_timeline(db, user_id, board.id, int(raw_tid))
    else:
        target = next((t for t in timelines if t.is_default), None) or (timelines[0] if timelines else None)
    return board, target, timelines


def get_timeline_state(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """读取当前画布激活时间轴的镜头排版、特效、音轨、字幕及对应画布节点 prompt 摘要。"""
    try:
        board, active, timelines = _resolve_board_and_timeline(db, user.id, args)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "not_found", "message": f"读取时间轴失败：{exc}"}
    if board is None or active is None:
        return {"ok": False, "code": "board_not_found", "message": "未找到可用画布或时间轴，请先创建或打开自由画布。"}

    data = tl_svc.normalize_timeline(active.timeline_json)
    placed = tl_svc.compute_video_layout(data.get("video_clips") or [])

    # 收集入轨镜头来源节点的画布上游生成器提示词，方便小映按剧情/prompt编排
    full_board = canvas_svc.get_board(db, user.id, board.id)
    nodes_by_id = {n.id: n for n in (full_board.nodes or []) if n.deleted_at is None}
    incoming_by_tgt: dict[int, list[int]] = {}
    for e in full_board.edges or []:
        if e.deleted_at is None:
            incoming_by_tgt.setdefault(e.to_node_id, []).append(e.from_node_id)

    def _prompt_hint(source_node_id: int | None) -> str | None:
        if not source_node_id:
            return None
        node = nodes_by_id.get(int(source_node_id))
        if node and isinstance(node.payload, dict):
            direct = node.payload.get("prompt")
            if direct:
                return str(direct)[:120]
        for up_id in incoming_by_tgt.get(int(source_node_id), []):
            up = nodes_by_id.get(up_id)
            if up and isinstance(up.payload, dict):
                p = up.payload.get("prompt") or (up.payload.get("params") or {}).get("prompt")
                if p:
                    return str(p)[:120]
        return None

    clips_summary = []
    for p in placed[:40]:
        c = p["clip"]
        clips_summary.append(
            {
                "id": c["id"],
                "index": p["index"] + 1,
                "start_ms": p["start_ms"],
                "end_ms": p["end_ms"],
                "duration_ms": p["duration_ms"],
                "transition_overlap_ms": p["transition_overlap_ms"],
                "media_type": c["media_type"],
                "resource_id": c["resource_id"],
                "source_node_id": c.get("source_node_id"),
                "title": c.get("title"),
                "trim_start_ms": c.get("trim_start_ms"),
                "trim_end_ms": c.get("trim_end_ms"),
                "speed": c.get("speed", 1.0),
                "reverse": bool(c.get("reverse")),
                "freeze_frame_ms": c.get("freeze_frame_ms"),
                "muted": bool(c.get("muted")),
                "transition_out": c.get("transition_out"),
                "color": (c.get("color") or {}).get("preset"),
                "ken_burns": c.get("ken_burns") if c["media_type"] == "image" else None,
                "canvas_prompt": _prompt_hint(c.get("source_node_id")),
            }
        )

    audio_summary = [
        {
            "id": tr["id"],
            "name": tr["name"],
            "role": tr["role"],
            "muted": tr["muted"],
            "volume": tr["volume"],
            "clips": [
                {
                    "id": ac["id"],
                    "resource_id": ac["resource_id"],
                    "title": ac.get("title"),
                    "start_ms": ac["start_ms"],
                    "trim_start_ms": ac.get("trim_start_ms"),
                    "trim_end_ms": ac.get("trim_end_ms"),
                    "volume": ac.get("volume", 1.0),
                    "fade_in_ms": ac.get("fade_in_ms", 0),
                    "fade_out_ms": ac.get("fade_out_ms", 0),
                }
                for ac in (tr.get("clips") or [])[:20]
            ],
        }
        for tr in (data.get("audio_tracks") or [])[:8]
    ]

    subs_summary = [
        {
            "id": sc["id"],
            "text": sc["text"],
            "start_ms": sc["start_ms"],
            "end_ms": sc["end_ms"],
        }
        for sc in (data.get("subtitle_clips") or [])[:50]
    ]

    recent_renders = (
        db.query(FreeCanvasTimelineRender)
        .filter(FreeCanvasTimelineRender.timeline_id == active.id)
        .order_by(FreeCanvasTimelineRender.id.desc())
        .limit(3)
        .all()
    )

    return {
        "ok": True,
        "data": {
            "board_id": board.id,
            "timeline_id": active.id,
            "title": active.title,
            "aspect_ratio": active.aspect_ratio,
            "fps": active.fps,
            "resolution_preset": active.resolution_preset,
            "duration_ms": tl_svc.timeline_duration_ms(data),
            "lock_version": active.lock_version,
            "versions": [
                {"id": t.id, "title": t.title, "is_default": bool(t.is_default), "duration_ms": t.duration_ms}
                for t in timelines[:12]
            ],
            "video_clips": clips_summary,
            "audio_tracks": audio_summary,
            "subtitle_clips": subs_summary,
            "recent_renders": [tl_svc.render_out(r) for r in recent_renders],
        },
    }


def timeline_add_clips(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """将画布节点或素材库资源加入时间轴主画面轨或音轨（前端桥接执行，可撤销）。"""
    raw_nids = [int(x) for x in (args.get("node_ids") or []) if str(x).isdigit()]
    raw_rids = [int(x) for x in (args.get("resource_ids") or []) if str(x).isdigit()]
    if not raw_nids and not raw_rids:
        return {"ok": False, "code": "invalid_args", "message": "请提供至少一个有效的 node_ids 或 resource_ids"}

    items: list[dict[str, Any]] = []
    res_ids_needed: list[int] = list(raw_rids[:20])
    nodes_by_id: dict[int, FreeCanvasNode] = {}
    if raw_nids:
        board_id = args.get("board_id")
        q = db.query(FreeCanvasNode).filter(FreeCanvasNode.id.in_(raw_nids[:20]), FreeCanvasNode.deleted_at.is_(None))
        if board_id:
            q = q.filter(FreeCanvasNode.board_id == int(board_id))
        for n in q.all():
            board = canvas_svc.get_board(db, user.id, n.board_id)
            if board:
                nodes_by_id[n.id] = n
                rid = (n.payload or {}).get("resource_id") if isinstance(n.payload, dict) else None
                if rid:
                    res_ids_needed.append(int(rid))

    res_by_id: dict[int, Resource] = {}
    if res_ids_needed:
        rows = (
            db.query(Resource)
            .filter(Resource.id.in_(res_ids_needed), Resource.owner_id == user.id, Resource.deleted_at.is_(None))
            .all()
        )
        res_by_id = {r.id: r for r in rows}

    for nid in raw_nids[:20]:
        node = nodes_by_id.get(nid)
        if not node or not isinstance(node.payload, dict):
            continue
        rid = int(node.payload.get("resource_id") or 0)
        res = res_by_id.get(rid)
        if not res or res.media_type not in ("video", "image", "audio"):
            continue
        dur_ms = int(round(float(res.duration) * 1000)) if getattr(res, "duration", None) else None
        items.append(
            {
                "node_id": str(node.id),
                "source_node_id": node.id,
                "resource_id": res.id,
                "media_type": res.media_type,
                "title": str(node.payload.get("title") or res.filename or f"#{res.id}")[:64],
                "duration_ms": dur_ms,
            }
        )

    for rid in raw_rids[:20]:
        res = res_by_id.get(rid)
        if not res or res.media_type not in ("video", "image", "audio"):
            continue
        dur_ms = int(round(float(res.duration) * 1000)) if getattr(res, "duration", None) else None
        items.append(
            {
                "node_id": "",
                "source_node_id": None,
                "resource_id": res.id,
                "media_type": res.media_type,
                "title": str(res.filename or f"#{res.id}")[:64],
                "duration_ms": dur_ms,
            }
        )

    if not items:
        return {"ok": False, "code": "not_found", "message": "未找到可加入时间轴的归属当前用户的媒体节点或素材"}

    audio_role = str(args.get("audio_role") or "bgm")
    if audio_role not in ("bgm", "voice", "sfx"):
        audio_role = "bgm"

    return {
        "ok": True,
        "data": {"added_count": len(items), "items": items},
        "timeline_op": {
            "op": "add_clips",
            "board_id": args.get("board_id"),
            "label": str(args.get("label") or f"Iris 加入 {len(items)} 个镜头/音频")[:60],
            "items": items,
            "insert_index": args.get("insert_index"),
            "audio_role": audio_role,
            "start_ms": args.get("start_ms"),
        },
        "message": f"已将 {len(items)} 个素材加入剪辑时间轴（支持 Ctrl+Z 撤销）。",
    }


def timeline_edit_clips(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:  # noqa: ARG001
    """批量对时间轴镜头排序、裁剪、分割、删除、变速/倒放/定格/转场/调色/运镜或画幅设置（前端桥接，可撤销）。"""
    ops = args.get("operations") or []
    if not isinstance(ops, list) or not ops:
        return {"ok": False, "code": "invalid_args", "message": "operations 必须为非空操作数组"}

    cleaned: list[dict[str, Any]] = []
    valid_actions = {"reorder", "trim", "split", "remove", "update", "set_settings"}
    for item in ops[:30]:
        if not isinstance(item, dict):
            continue
        act = str(item.get("action") or "").strip()
        if act not in valid_actions:
            continue
        cleaned.append(dict(item))

    if not cleaned:
        return {"ok": False, "code": "invalid_args", "message": "operations 中没有可识别的剪辑指令"}

    label = str(args.get("label") or f"Iris 编排时间轴 ({len(cleaned)} 项修改)")[:60]
    return {
        "ok": True,
        "data": {"op_count": len(cleaned), "label": label},
        "timeline_op": {
            "op": "edit_clips",
            "board_id": args.get("board_id"),
            "label": label,
            "operations": cleaned,
        },
        "message": f"已应用时间轴编排「{label}」（支持 Ctrl+Z 撤销）。",
    }


def timeline_upsert_subtitles(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """新增、替换或按文案自动切分对齐时间轴字幕（前端桥接，可撤销）。"""
    mode = str(args.get("mode") or "upsert")
    if mode not in ("replace", "append", "upsert"):
        mode = "upsert"

    raw_subs = args.get("subtitles") or []
    auto_text = str(args.get("auto_text") or "").strip()

    cleaned_subs: list[dict[str, Any]] = []
    if isinstance(raw_subs, list) and raw_subs:
        for s in raw_subs[:80]:
            if not isinstance(s, dict):
                continue
            txt = str(s.get("text") or "").strip()[:300]
            if not txt:
                continue
            s_ms = max(0, int(s.get("start_ms") or 0))
            e_ms = max(s_ms + 200, int(s.get("end_ms") or (s_ms + 2200)))
            cleaned_subs.append(
                {
                    "id": s.get("id"),
                    "text": txt,
                    "start_ms": s_ms,
                    "end_ms": e_ms,
                    "style": tl_svc._normalize_subtitle_style(s.get("style")),  # noqa: SLF001
                }
            )
    elif auto_text:
        lines = tl_svc._split_dialogue_lines(auto_text)  # noqa: SLF001
        if not lines:
            return {"ok": False, "code": "invalid_args", "message": "auto_text 未能切分出有效台词"}
        # 计算参考总时长（若已有激活时间轴则对齐主轨总时长）
        total_ms = 0
        try:
            _, active, _ = _resolve_board_and_timeline(db, user.id, args)
            if active:
                total_ms = tl_svc.timeline_duration_ms(tl_svc.normalize_timeline(active.timeline_json))
        except Exception:  # noqa: BLE001
            total_ms = 0
        span_start = max(0, int(args.get("start_ms") or 0))
        raw_end = args.get("end_ms")
        span_end = int(raw_end) if raw_end and int(raw_end) > span_start else (total_ms if total_ms > span_start else span_start + len(lines) * 2500)
        span = max(len(lines) * 500, span_end - span_start)
        weights = [max(2, len(l)) for l in lines]
        total_w = max(1, sum(weights))
        norm_style = tl_svc._normalize_subtitle_style(args.get("style"))  # noqa: SLF001
        cursor = float(span_start)
        for i, (line, w) in enumerate(zip(lines, weights)):
            seg = span * (w / total_w)
            s_ms = int(round(cursor))
            e_ms = max(s_ms + 300, span_end if i == len(lines) - 1 else int(round(cursor + seg)))
            cleaned_subs.append({"text": line, "start_ms": s_ms, "end_ms": e_ms, "style": norm_style})
            cursor += seg
        if "mode" not in args:
            mode = "replace"
    else:
        return {"ok": False, "code": "invalid_args", "message": "请提供 subtitles 数组或 auto_text 文本"}

    label = str(args.get("label") or f"Iris 配置 {len(cleaned_subs)} 条字幕")[:60]
    return {
        "ok": True,
        "data": {"subtitle_count": len(cleaned_subs), "mode": mode},
        "timeline_op": {
            "op": "upsert_subtitles",
            "board_id": args.get("board_id"),
            "label": label,
            "mode": mode,
            "subtitles": cleaned_subs,
        },
        "message": f"已向时间轴写入 {len(cleaned_subs)} 条字幕（支持 Ctrl+Z 撤销）。",
    }


def timeline_clear(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """提案：清空整条时间轴或指定轨道（破坏性操作，必须经确认卡批准）。"""
    try:
        board, active, _ = _resolve_board_and_timeline(db, user.id, args)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "not_found", "message": f"未找到时间轴：{exc}"}
    if board is None or active is None:
        return {"ok": False, "code": "not_found", "message": "未找到可操作的时间轴"}

    scope = str(args.get("scope") or "all")
    if scope not in ("all", "video", "audio", "subtitles"):
        scope = "all"
    scope_cn = {"all": "全部轨道（主画面+音频+字幕）", "video": "主画面轨", "audio": "全部音频轨", "subtitles": "全部字幕"}[scope]
    return {
        "ok": True,
        "action_required": True,
        "action_type": "timeline_clear",
        "message": f"准备清空「{active.title}」的{scope_cn}，不会删除画布原素材，请确认。",
        "data": {"board_id": board.id, "timeline_id": active.id, "scope": scope},
    }


def timeline_start_render(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """提案：启动后台 FFmpeg 成片渲染导出（消耗计算资源，必须经确认卡批准）。"""
    try:
        board, active, _ = _resolve_board_and_timeline(db, user.id, args)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "not_found", "message": f"未找到时间轴：{exc}"}
    if board is None or active is None:
        return {"ok": False, "code": "not_found", "message": "未找到可导出的时间轴"}

    data = tl_svc.normalize_timeline(active.timeline_json)
    if not (data.get("video_clips") or []):
        return {"ok": False, "code": "empty_timeline", "message": "时间轴主画面轨为空，请先加入视频或图片片段再导出。"}

    res_preset = str(args.get("resolution_preset") or active.resolution_preset or "1080p")
    if res_preset not in ("720p", "1080p", "source"):
        res_preset = "1080p"
    fps_val = int(args.get("fps") or active.fps or 30)
    if fps_val not in (24, 30):
        fps_val = 30
    write_back = bool(args.get("write_back_canvas", True))

    return {
        "ok": True,
        "action_required": True,
        "action_type": "timeline_start_render",
        "message": f"准备导出「{active.title}」为 {res_preset} / {fps_val}fps MP4（{'完成后回写画布' if write_back else '仅保存至素材库'}），请确认。",
        "data": {
            "board_id": board.id,
            "timeline_id": active.id,
            "resolution_preset": res_preset,
            "fps": fps_val,
            "write_back_canvas": write_back,
        },
    }


def execute_confirmed_timeline_action(db: Session, action: AssistantAction) -> dict[str, Any]:
    """用户确认高开销/破坏性时间轴操作后，由服务端正式执行。"""
    payload = action.payload or {}
    proposal_data = (payload.get("proposal") or {}).get("data") or {}
    args = payload.get("args") or {}
    board_id = int(proposal_data.get("board_id") or args.get("board_id") or 0)
    timeline_id = int(proposal_data.get("timeline_id") or args.get("timeline_id") or 0)

    if action.action_type == "timeline_clear":
        scope = str(proposal_data.get("scope") or args.get("scope") or "all")
        t = tl_svc.get_timeline(db, action.owner_id, board_id, timeline_id)
        cur = tl_svc.normalize_timeline(t.timeline_json)
        if scope in ("all", "video"):
            cur["video_clips"] = []
        if scope in ("all", "audio"):
            cur["audio_tracks"] = []
        if scope in ("all", "subtitles"):
            cur["subtitle_clips"] = []
        updated = tl_svc.patch_timeline(
            db,
            action.owner_id,
            board_id,
            timeline_id,
            lock_version=t.lock_version,
            timeline=cur,
        )
        return {
            "batch_id": 0,
            "task_ids": [],
            "board_id": board_id,
            "timeline_id": updated.id,
            "scope": scope,
            "lock_version": updated.lock_version,
        }

    if action.action_type == "timeline_start_render":
        res_preset = str(proposal_data.get("resolution_preset") or args.get("resolution_preset") or "1080p")
        fps_val = int(proposal_data.get("fps") or args.get("fps") or 30)
        write_back = bool(proposal_data.get("write_back_canvas", True))
        job = tl_svc.start_render(
            db,
            action.owner_id,
            board_id,
            timeline_id,
            resolution_preset=res_preset,
            fps=fps_val,
            write_back_canvas=write_back,
        )
        return {
            "batch_id": 0,
            "task_ids": [],
            "board_id": board_id,
            "timeline_id": timeline_id,
            "render_id": job.id,
            "status": job.status,
        }

    return {"batch_id": 0, "task_ids": []}
