"""AI 助手（Iris）全站共享角色库 / 场景道具库协同工具集（Phase 3）。

- L0 只读：list_global_assets / get_global_asset
- L1 写提案与画布协同：upsert_global_asset / canvas_place_global_assets
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import GlobalAsset, GlobalAssetVariant
from app.services import global_asset_service as ga_svc


def list_global_assets(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """检索全站共享的角色库与场景道具库。"""
    kind = args.get("kind")
    q = args.get("q")
    tag = args.get("tag")
    limit = min(30, max(1, int(args.get("limit") or 12)))
    res = ga_svc.list_assets(db, kind=kind, q=q, tag=tag)
    items = []
    for item in res["items"][:limit]:
        items.append({
            "id": item["id"],
            "kind": item["kind"],
            "name": item["name"],
            "aliases": item.get("aliases") or [],
            "tags": item.get("tags") or [],
            "prompt_snippet": (item.get("prompt_snippet") or "")[:240],
            "negative_prompt": (item.get("negative_prompt") or "")[:120],
            "primary_resource_id": item.get("primary_resource_id"),
            "version": item.get("version"),
            "variants": [
                {
                    "id": v["id"],
                    "name": v["name"],
                    "prompt_snippet": (v.get("prompt_snippet") or "")[:140],
                    "primary_resource_id": v.get("primary_resource_id"),
                    "version": v.get("version"),
                }
                for v in (item.get("variants") or [])[:6]
            ],
        })
    return {
        "ok": True,
        "data": {
            "total": res["total"],
            "showing": len(items),
            "all_tags": res["all_tags"][:20],
            "items": items,
        },
    }


def get_global_asset(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """查看单个角色/场景/道具的完整档案、变体与版本历史。"""
    try:
        asset_id = int(args.get("asset_id") or 0)
    except (TypeError, ValueError):
        asset_id = 0
    if asset_id <= 0:
        return {"ok": False, "code": "invalid_args", "message": "请提供有效的 asset_id"}
    try:
        detail = ga_svc.get_asset(db, asset_id)
    except ga_svc.GlobalAssetNotFoundError as exc:
        return {"ok": False, "code": "not_found", "message": str(exc)}
    detail["versions"] = (detail.get("versions") or [])[:10]
    return {"ok": True, "data": detail}


def upsert_global_asset(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """新建或更新全站共享角色/场景/道具卡片（可同时追加造型/状态变体）。"""
    raw_id = args.get("asset_id")
    asset_id = int(raw_id) if raw_id else None
    variant_name = str(args.get("variant_name") or "").strip()
    variant_prompt = str(args.get("variant_prompt") or "").strip()
    variant_resource_id = args.get("variant_resource_id")

    try:
        if asset_id:
            patch: dict[str, Any] = {}
            for k in ("kind", "name", "aliases", "tags", "prompt_snippet", "negative_prompt", "primary_resource_id", "reference_resource_ids"):
                if k in args and args[k] is not None:
                    patch[k] = args[k]
            saved = ga_svc.update_asset(db, user.id, asset_id, **patch) if patch else ga_svc.get_asset(db, asset_id)
            if variant_name:
                ga_svc.create_variant(
                    db,
                    user.id,
                    asset_id,
                    name=variant_name,
                    prompt_snippet=variant_prompt,
                    primary_resource_id=int(variant_resource_id) if variant_resource_id else None,
                )
                saved = ga_svc.get_asset(db, asset_id)
            action_label = "更新全局资产"
        else:
            saved = ga_svc.create_asset(
                db,
                user.id,
                kind=str(args.get("kind") or "character"),
                name=str(args.get("name") or ""),
                aliases=args.get("aliases"),
                tags=args.get("tags"),
                prompt_snippet=str(args.get("prompt_snippet") or ""),
                negative_prompt=str(args.get("negative_prompt") or ""),
                primary_resource_id=int(args["primary_resource_id"]) if args.get("primary_resource_id") else None,
                reference_resource_ids=args.get("reference_resource_ids"),
            )
            if variant_name:
                ga_svc.create_variant(
                    db,
                    user.id,
                    saved["id"],
                    name=variant_name,
                    prompt_snippet=variant_prompt,
                    primary_resource_id=int(variant_resource_id) if variant_resource_id else None,
                )
                saved = ga_svc.get_asset(db, saved["id"])
            action_label = "新建全局资产"
    except ga_svc.GlobalAssetError as exc:
        return {"ok": False, "code": "invalid_args", "message": str(exc)}

    return {
        "ok": True,
        "data": {
            "id": saved["id"],
            "kind": saved["kind"],
            "name": saved["name"],
            "version": saved["version"],
            "primary_resource_id": saved.get("primary_resource_id"),
            "variants_count": len(saved.get("variants") or []),
        },
        "message": f"已{action_label}「{saved['name']}」(#{saved['id']})。",
    }


def canvas_place_global_assets(db: Session, user: Any, args: dict[str, Any]) -> dict[str, Any]:
    """把指定全局角色/场景/道具放到当前自由画布上；可选连入目标生成节点并注入设定提示词（可撤销）。"""
    raw_items = args.get("asset_items") or []
    if not raw_items and args.get("asset_ids"):
        raw_items = [{"asset_id": aid} for aid in (args.get("asset_ids") or [])]
    if not isinstance(raw_items, list) or not raw_items:
        return {"ok": False, "code": "invalid_args", "message": "请提供 asset_items 或 asset_ids"}

    resolved: list[dict[str, Any]] = []
    for entry in raw_items[:8]:
        if not isinstance(entry, dict):
            continue
        try:
            aid = int(entry.get("asset_id") or 0)
        except (TypeError, ValueError):
            continue
        if aid <= 0:
            continue
        asset = db.query(GlobalAsset).filter(GlobalAsset.id == aid, GlobalAsset.deleted_at.is_(None)).first()
        if not asset:
            continue

        vid = entry.get("variant_id")
        variant: GlobalAssetVariant | None = None
        if vid:
            try:
                vid_int = int(vid)
                variant = (
                    db.query(GlobalAssetVariant)
                    .filter(
                        GlobalAssetVariant.id == vid_int,
                        GlobalAssetVariant.asset_id == asset.id,
                        GlobalAssetVariant.deleted_at.is_(None),
                    )
                    .first()
                )
            except (TypeError, ValueError):
                variant = None

        rid = (variant.primary_resource_id if variant else None) or asset.primary_resource_id
        snippet_parts = [s.strip() for s in (asset.prompt_snippet, variant.prompt_snippet if variant else "") if s and s.strip()]
        resolved.append({
            "asset_id": asset.id,
            "variant_id": variant.id if variant else None,
            "kind": asset.kind,
            "name": asset.name,
            "variant_name": variant.name if variant else "",
            "version": (variant.version if variant else asset.version) or 1,
            "resource_id": rid,
            "prompt_snippet": ", ".join(snippet_parts) or asset.name,
        })

    if not resolved:
        return {"ok": False, "code": "not_found", "message": "未找到匹配的全局角色/场景/道具"}

    target_gen_id = args.get("target_generator_node_id")
    inject_prompt = bool(args.get("inject_prompt", True))
    label = f"Iris 投放 {len(resolved)} 个全局资产"
    return {
        "ok": True,
        "data": {
            "count": len(resolved),
            "target_generator_node_id": target_gen_id,
            "items": [{"asset_id": i["asset_id"], "name": i["name"], "resource_id": i["resource_id"]} for i in resolved],
        },
        "canvas_op": {
            "op": "place_global_assets",
            "board_id": args.get("board_id"),
            "label": label,
            "items": resolved,
            "target_generator_node_id": target_gen_id,
            "inject_prompt": inject_prompt,
        },
        "message": f"已下发将「{'、'.join(i['name'] for i in resolved)}」投放到当前画布（支持 Ctrl+Z 撤销）。",
    }
