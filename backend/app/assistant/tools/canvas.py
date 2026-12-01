"""AI 助手自由画布协同工具集（Phase 4）。

- L0 只读：get_canvas_state（读取画布节点、连线、失败状态与参数摘要）；
- L1 前端桥接：canvas_add_assets / canvas_upsert_nodes / canvas_connect_nodes / canvas_layout_nodes / canvas_build_pipeline
  通过返回 canvas_op 字段，由 SSE 直接推送前端 CanvasCommandBridge 落入画布撤销栈；
- 高开销/破坏性：canvas_run_nodes / canvas_delete_nodes 必须走两阶段确认卡，确认后由服务端执行。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import AssistantAction, Resource
from app.short_drama import free_canvas_run, free_canvas_service as canvas_svc


def _resolve_board(db: Session, user_id: int, board_id: Any):
    if board_id:
        return canvas_svc.get_board(db, user_id, int(board_id))
    boards = canvas_svc.list_boards(db, user_id)
    if not boards:
        return None
    return canvas_svc.get_board(db, user_id, boards[0].id)


def get_canvas_state(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """读取自由画布当前节点、连线、标签及失败节点摘要。"""
    try:
        board = _resolve_board(db, user.id, args.get("board_id"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "board_not_found", "message": f"未找到画布：{exc}"}
    if board is None:
        return {"ok": False, "code": "board_not_found", "message": "当前还没有自由画布，请先打开自由画布创建。"}

    out = canvas_svc.board_out(board)
    nodes_brief = []
    failed_nodes = []
    for n in (out.get("nodes") or [])[:40]:
        payload = n.get("payload") or {}
        prompt = str(payload.get("prompt") or (payload.get("params") or {}).get("prompt") or "")[:160]
        brief = {
            "id": n.get("id"),
            "kind": n.get("kind"),
            "x": n.get("x"),
            "y": n.get("y"),
            "resource_id": payload.get("resource_id"),
            "workflow_name": payload.get("workflow_name"),
            "prompt": prompt,
            "status": payload.get("status"),
            "error": str(payload.get("error") or "")[:160] or None,
        }
        nodes_brief.append(brief)
        if brief["error"] or brief["status"] == "failed":
            failed_nodes.append(brief)

    return {
        "ok": True,
        "data": {
            "board_id": out["id"],
            "name": out.get("name"),
            "lock_version": out.get("lock_version"),
            "node_count": len(out.get("nodes") or []),
            "edge_count": len(out.get("edges") or []),
            "nodes": nodes_brief,
            "edges": [
                {
                    "id": e.get("id"),
                    "source": e.get("source_node_id"),
                    "target": e.get("target_node_id"),
                    "target_handle": e.get("target_handle"),
                }
                for e in (out.get("edges") or [])[:50]
            ],
            "failed_nodes": failed_nodes[:10],
        },
    }


def canvas_add_assets(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """把指定素材库资源添加到当前自由画布（前端桥接执行，可 Ctrl+Z 撤销）。"""
    raw_ids = args.get("resource_ids") or []
    ids: list[int] = []
    for x in raw_ids[:12]:
        try:
            v = int(x)
            if v > 0:
                ids.append(v)
        except (TypeError, ValueError):
            continue
    if not ids:
        return {"ok": False, "code": "invalid_args", "message": "请提供至少一个有效的 resource_ids"}

    rows = (
        db.query(Resource)
        .filter(Resource.id.in_(ids), Resource.owner_id == user.id, Resource.deleted_at.is_(None))
        .all()
    )
    by_id = {r.id: r for r in rows}
    assets = [
        {
            "resource_id": by_id[rid].id,
            "filename": by_id[rid].filename,
            "media_type": by_id[rid].media_type,
            "width": by_id[rid].width,
            "height": by_id[rid].height,
        }
        for rid in ids
        if rid in by_id
    ]
    if not assets:
        return {"ok": False, "code": "not_found", "message": "未找到归属当前用户的有效素材"}

    return {
        "ok": True,
        "data": {"added_count": len(assets), "resource_ids": [a["resource_id"] for a in assets]},
        "canvas_op": {
            "op": "add_assets",
            "board_id": args.get("board_id"),
            "label": f"Iris 添加 {len(assets)} 个素材节点",
            "assets": assets,
        },
        "message": f"已下发添加 {len(assets)} 个素材到当前画布（支持撤销）。",
    }


def canvas_upsert_nodes(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """在当前自由画布新建或修改节点（如润色提示词、添加便签或生成节点，前端桥接执行）。"""
    nodes = args.get("nodes") or []
    if not isinstance(nodes, list) or not nodes:
        return {"ok": False, "code": "invalid_args", "message": "nodes 必须为非空数组"}
    cleaned: list[dict[str, Any]] = []
    for item in nodes[:12]:
        if not isinstance(item, dict):
            continue
        cleaned.append(
            {
                "id": item.get("id"),
                "client_key": item.get("client_key"),
                "kind": item.get("kind") or "generator",
                "x": item.get("x"),
                "y": item.get("y"),
                "title": item.get("title"),
                "text": item.get("text"),
                "prompt": item.get("prompt"),
                "generation_type_code": item.get("generation_type_code"),
                "workflow_id": item.get("workflow_id"),
                "params": item.get("params") if isinstance(item.get("params"), dict) else {},
            }
        )
    label = str(args.get("label") or f"Iris 编排 {len(cleaned)} 个节点")[:60]
    return {
        "ok": True,
        "data": {"count": len(cleaned), "label": label},
        "canvas_op": {
            "op": "upsert_nodes",
            "board_id": args.get("board_id"),
            "label": label,
            "nodes": cleaned,
        },
        "message": f"已向当前画布应用「{label}」（支持 Ctrl+Z 撤销）。",
    }


def canvas_connect_nodes(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """在当前自由画布建立节点连线（前端桥接执行）。"""
    edges = args.get("edges") or []
    if not isinstance(edges, list) or not edges:
        return {"ok": False, "code": "invalid_args", "message": "edges 必须为非空数组"}
    cleaned = [
        {
            "source": e.get("source"),
            "target": e.get("target"),
            "source_handle": e.get("source_handle") or "out",
            "target_handle": e.get("target_handle") or "in",
        }
        for e in edges[:20]
        if isinstance(e, dict) and e.get("source") is not None and e.get("target") is not None
    ]
    return {
        "ok": True,
        "data": {"edge_count": len(cleaned)},
        "canvas_op": {
            "op": "connect_nodes",
            "board_id": args.get("board_id"),
            "label": f"Iris 建立 {len(cleaned)} 条连线",
            "edges": cleaned,
        },
        "message": f"已建立 {len(cleaned)} 条画布连线（支持撤销）。",
    }


def canvas_layout_nodes(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """整理当前自由画布节点排版（对齐或等距分布，前端桥接执行）。"""
    mode = str(args.get("mode") or "distribute_h")
    node_ids = [int(x) for x in (args.get("node_ids") or []) if str(x).lstrip("-").isdigit()]
    return {
        "ok": True,
        "data": {"mode": mode, "node_ids": node_ids},
        "canvas_op": {
            "op": "layout_nodes",
            "board_id": args.get("board_id"),
            "label": f"Iris 整理画布排版（{mode}）",
            "mode": mode,
            "node_ids": node_ids,
        },
        "message": "已整理画布节点排版（支持撤销）。",
    }


def canvas_build_pipeline(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """按多步意图在画布上铺设子图（节点 + 连线作为单条可撤销记录，前端桥接执行）。"""
    nodes = args.get("nodes") or []
    edges = args.get("edges") or []
    if not isinstance(nodes, list) or not nodes:
        return {"ok": False, "code": "invalid_args", "message": "nodes 不能为空"}
    label = str(args.get("label") or "Iris 搭建多步工作流子图")[:60]
    return {
        "ok": True,
        "data": {"node_count": len(nodes), "edge_count": len(edges), "label": label},
        "canvas_op": {
            "op": "build_pipeline",
            "board_id": args.get("board_id"),
            "label": label,
            "nodes": nodes[:12],
            "edges": edges[:20],
        },
        "message": f"已在画布铺设「{label}」（{len(nodes)} 节点，{len(edges)} 连线，支持一键撤销）。",
    }


def canvas_run_nodes(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """提案：运行自由画布中的生成节点（消耗算力，必须经确认卡批准）。"""
    board_id = args.get("board_id")
    node_ids = [int(x) for x in (args.get("node_ids") or []) if str(x).isdigit()]
    if not board_id or not node_ids:
        return {"ok": False, "code": "invalid_args", "message": "运行画布节点需提供 board_id 和已保存的 node_ids"}
    return {
        "ok": True,
        "action_required": True,
        "action_type": "canvas_run_nodes",
        "message": f"准备运行画布 #{board_id} 中的 {len(node_ids)} 个生成节点（ID: {node_ids[:6]}），请确认。",
        "data": {"board_id": int(board_id), "node_ids": node_ids},
    }


def canvas_delete_nodes(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """提案：删除自由画布中的指定节点（破坏性操作，必须经确认卡批准）。"""
    board_id = args.get("board_id")
    node_ids = [int(x) for x in (args.get("node_ids") or []) if str(x).isdigit()]
    if not board_id or not node_ids:
        return {"ok": False, "code": "invalid_args", "message": "删除画布节点需提供 board_id 和 node_ids"}
    return {
        "ok": True,
        "action_required": True,
        "action_type": "canvas_delete_nodes",
        "message": f"准备删除画布 #{board_id} 中的 {len(node_ids)} 个节点（ID: {node_ids[:6]}），删除后可在画布撤销，请确认。",
        "data": {"board_id": int(board_id), "node_ids": node_ids},
    }


def execute_confirmed_canvas_action(db: Session, action: AssistantAction) -> dict[str, Any]:
    """确认后由服务端执行自由画布高开销/破坏性动作。"""
    args = (action.payload or {}).get("args") or {}
    board_id = int(args.get("board_id") or 0)
    node_ids = [int(x) for x in (args.get("node_ids") or []) if str(x).isdigit()]
    if action.action_type == "canvas_run_nodes":
        summary = free_canvas_run.run_nodes(db, action.owner_id, board_id, node_ids)
        return {
            "batch_id": summary.get("batch_id") or 0,
            "task_ids": summary.get("task_ids") or [],
            "summary": summary,
        }
    if action.action_type == "canvas_delete_nodes":
        board = canvas_svc.get_board(db, action.owner_id, board_id)
        updated = canvas_svc.apply_delta(
            db,
            action.owner_id,
            board_id,
            lock_version=board.lock_version,
            upsert_nodes=[],
            remove_node_ids=node_ids,
            upsert_edges=[],
            remove_edge_ids=[],
        )
        return {"batch_id": 0, "task_ids": [], "board_id": updated.id, "removed_node_ids": node_ids}
    return {"batch_id": 0, "task_ids": []}
