"""全站共享角色库与场景道具库业务逻辑。"""
from __future__ import annotations

from datetime import datetime, timezone
import threading
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Character,
    CharacterVariant,
    GlobalAsset,
    GlobalAssetVariant,
    GlobalAssetVersion,
    Location,
    Prop,
    Resource,
    Setting,
    ShortDramaProject,
)
from app.models.global_assets import GLOBAL_ASSET_KINDS

DEFAULT_PROMPT_TEMPLATES: dict[str, str] = {
    "character_turnaround": (
        "【角色三视图资产参考图】\n"
        "画幅：16:9 横屏，白底纯色干净背景，标准角色设定三视图拆解。\n"
        "排版：左侧正面全身站姿，中间背面全身站姿，右侧大比例面部特写。\n"
        "角色名称：{{名称}}\n"
        "设定描述：{{描述}}"
    ),
    "character_portrait": "白色干净背景，正面半身/全身定妆照，光线均匀，清晰呈现人物五官与服装细节：{{名称}}，{{描述}}",
    "scene_concept": "影视级场景概念设定图，无人空镜，完整展示空间纵深、建筑结构、材质与氛围光影：{{名称}}，{{描述}}",
    "prop_concept": "纯净中性背景，核心道具多角度特写设定图，清晰质感与细节刻画：{{名称}}，{{描述}}",
}
PROMPT_TEMPLATE_SETTING_KEY = "global_asset_prompt_templates"


class GlobalAssetError(Exception):
    pass


class GlobalAssetNotFoundError(GlobalAssetError):
    pass


class GlobalAssetValidationError(GlobalAssetError):
    pass


def _clean_str_list(values: list[str] | None, *, max_len: int = 64, limit: int = 32) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        text = str(raw or "").strip()[:max_len]
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def _clean_int_list(values: list[int] | None, *, limit: int = 40) -> list[int]:
    out: list[int] = []
    seen: set[int] = set()
    for raw in values or []:
        try:
            num = int(raw)
        except (TypeError, ValueError):
            continue
        if num <= 0 or num in seen:
            continue
        seen.add(num)
        out.append(num)
        if len(out) >= limit:
            break
    return out


def _ensure_resource(db: Session, resource_id: int | None) -> int | None:
    if resource_id is None:
        return None
    rid = int(resource_id)
    if rid <= 0:
        raise GlobalAssetValidationError("无效的素材 ID")
    res = db.get(Resource, rid)
    if not res or res.deleted_at is not None:
        raise GlobalAssetValidationError(f"素材 #{rid} 不存在或已删除")
    return rid


def _validate_kind(kind: str) -> str:
    k = str(kind or "").strip()
    if k not in GLOBAL_ASSET_KINDS:
        raise GlobalAssetValidationError("资产类型仅支持 character / scene / prop")
    return k


_SHARED_RESOURCE_CACHE_TTL_SEC = 15.0
_SHARED_RESOURCE_CACHE_LOCK = threading.Lock()
_SHARED_RESOURCE_CACHE: dict[int, tuple[float, frozenset[int]]] = {}


def _bind_cache_key(db: Session) -> int:
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    return id(engine)


def invalidate_shared_resource_cache(db: Session | None = None) -> None:
    with _SHARED_RESOURCE_CACHE_LOCK:
        if db is None:
            _SHARED_RESOURCE_CACHE.clear()
        else:
            _SHARED_RESOURCE_CACHE.pop(_bind_cache_key(db), None)


def _load_shared_resource_ids(db: Session) -> frozenset[int]:
    ids: set[int] = set()
    for primary_id, ref_ids in (
        db.query(GlobalAsset.primary_resource_id, GlobalAsset.reference_resource_ids)
        .filter(GlobalAsset.deleted_at.is_(None))
        .all()
    ):
        if primary_id:
            ids.add(int(primary_id))
        for rid in ref_ids or ():
            if rid:
                ids.add(int(rid))
    for primary_id, ref_ids in (
        db.query(GlobalAssetVariant.primary_resource_id, GlobalAssetVariant.reference_resource_ids)
        .filter(GlobalAssetVariant.deleted_at.is_(None))
        .all()
    ):
        if primary_id:
            ids.add(int(primary_id))
        for rid in ref_ids or ():
            if rid:
                ids.add(int(rid))
    for (rid,) in (
        db.query(GlobalAssetVersion.resource_id)
        .join(GlobalAsset, GlobalAsset.id == GlobalAssetVersion.asset_id)
        .filter(GlobalAsset.deleted_at.is_(None))
        .all()
    ):
        if rid:
            ids.add(int(rid))
    return frozenset(ids)


def is_resource_shared_in_global_assets(db: Session, resource_id: int) -> bool:
    """检查素材是否被任一未删除的全站共享资产/变体/版本引用（15s 内存集合缓存避免每次看图全表扫 JSON）。"""
    key = _bind_cache_key(db)
    now = time.monotonic()
    with _SHARED_RESOURCE_CACHE_LOCK:
        cached = _SHARED_RESOURCE_CACHE.get(key)
        if cached and now - cached[0] < _SHARED_RESOURCE_CACHE_TTL_SEC:
            return resource_id in cached[1]
    shared_ids = _load_shared_resource_ids(db)
    with _SHARED_RESOURCE_CACHE_LOCK:
        _SHARED_RESOURCE_CACHE[key] = (time.monotonic(), shared_ids)
    return resource_id in shared_ids


def variant_out(variant: GlobalAssetVariant) -> dict[str, Any]:
    return {
        "id": variant.id,
        "asset_id": variant.asset_id,
        "name": variant.name,
        "prompt_snippet": variant.prompt_snippet,
        "primary_resource_id": variant.primary_resource_id,
        "reference_resource_ids": list(variant.reference_resource_ids or []),
        "version": variant.version,
        "is_default": bool(variant.is_default),
        "sort_order": variant.sort_order,
        "created_by": variant.created_by,
        "updated_by": variant.updated_by,
        "created_at": variant.created_at.isoformat() if variant.created_at else None,
        "updated_at": variant.updated_at.isoformat() if variant.updated_at else None,
    }


def version_out(ver: GlobalAssetVersion) -> dict[str, Any]:
    return {
        "id": ver.id,
        "asset_id": ver.asset_id,
        "variant_id": ver.variant_id,
        "version_no": ver.version_no,
        "resource_id": ver.resource_id,
        "source_task_id": ver.source_task_id,
        "purpose": ver.purpose,
        "prompt": ver.prompt,
        "generation_snapshot": dict(ver.generation_snapshot or {}),
        "is_current": bool(ver.is_current),
        "created_by": ver.created_by,
        "created_at": ver.created_at.isoformat() if ver.created_at else None,
    }


def asset_out(asset: GlobalAsset, *, include_versions: bool = False) -> dict[str, Any]:
    active_variants = [v for v in (asset.variants or []) if v.deleted_at is None]
    out: dict[str, Any] = {
        "id": asset.id,
        "kind": asset.kind,
        "name": asset.name,
        "aliases": list(asset.aliases or []),
        "tags": list(asset.tags or []),
        "prompt_snippet": asset.prompt_snippet,
        "negative_prompt": asset.negative_prompt,
        "extra_meta": dict(asset.extra_meta or {}),
        "primary_resource_id": asset.primary_resource_id,
        "reference_resource_ids": list(asset.reference_resource_ids or []),
        "version": asset.version,
        "created_by": asset.created_by,
        "updated_by": asset.updated_by,
        "legacy_source": asset.legacy_source,
        "variants": [variant_out(v) for v in active_variants],
        "created_at": asset.created_at.isoformat() if asset.created_at else None,
        "updated_at": asset.updated_at.isoformat() if asset.updated_at else None,
    }
    if include_versions:
        out["versions"] = [version_out(ver) for ver in (asset.versions or [])]
    return out


def _load_asset(db: Session, asset_id: int, *, with_versions: bool = True) -> GlobalAsset:
    q = db.query(GlobalAsset).options(selectinload(GlobalAsset.variants))
    if with_versions:
        q = q.options(selectinload(GlobalAsset.versions))
    asset = q.filter(GlobalAsset.id == asset_id, GlobalAsset.deleted_at.is_(None)).first()
    if not asset:
        raise GlobalAssetNotFoundError("资产不存在或已删除")
    return asset


def _record_adopt_version(
    db: Session,
    asset: GlobalAsset,
    *,
    resource_id: int,
    user_id: int | None,
    variant_id: int | None = None,
    purpose: str = "manual_adopt",
    prompt: str = "",
) -> GlobalAssetVersion:
    max_no = (
        db.query(func.max(GlobalAssetVersion.version_no))
        .filter(GlobalAssetVersion.asset_id == asset.id)
        .scalar()
    ) or 0
    # 取消同一作用域（主资产或同一变体）旧的 is_current
    scope_q = db.query(GlobalAssetVersion).filter(GlobalAssetVersion.asset_id == asset.id)
    if variant_id is None:
        scope_q = scope_q.filter(GlobalAssetVersion.variant_id.is_(None))
    else:
        scope_q = scope_q.filter(GlobalAssetVersion.variant_id == variant_id)
    scope_q.update({"is_current": False}, synchronize_session=False)

    ver = GlobalAssetVersion(
        asset_id=asset.id,
        variant_id=variant_id,
        version_no=int(max_no) + 1,
        resource_id=resource_id,
        purpose=purpose,
        prompt=prompt or asset.prompt_snippet or "",
        is_current=True,
        created_by=user_id,
    )
    db.add(ver)
    return ver


def list_assets(
    db: Session,
    *,
    kind: str | None = None,
    q: str | None = None,
    tag: str | None = None,
) -> dict[str, Any]:
    query = (
        db.query(GlobalAsset)
        .options(selectinload(GlobalAsset.variants))
        .filter(GlobalAsset.deleted_at.is_(None))
    )
    k = str(kind or "").strip()
    if k == "scene_prop":
        query = query.filter(GlobalAsset.kind.in_(("scene", "prop")))
    elif k in GLOBAL_ASSET_KINDS:
        query = query.filter(GlobalAsset.kind == k)

    rows = query.order_by(GlobalAsset.updated_at.desc(), GlobalAsset.id.desc()).all()

    all_tags_set: set[str] = set()
    for row in rows:
        for t in row.tags or []:
            if t:
                all_tags_set.add(str(t))

    needle = str(q or "").strip().lower()
    tag_filter = str(tag or "").strip()
    filtered: list[GlobalAsset] = []
    for row in rows:
        if tag_filter and tag_filter not in (row.tags or []):
            continue
        if needle:
            hay = " ".join(
                [
                    row.name or "",
                    " ".join(row.aliases or []),
                    " ".join(row.tags or []),
                    row.prompt_snippet or "",
                    " ".join(v.name for v in (row.variants or []) if v.deleted_at is None),
                ]
            ).lower()
            if needle not in hay:
                continue
        filtered.append(row)

    return {
        "items": [asset_out(item, include_versions=False) for item in filtered],
        "total": len(filtered),
        "all_tags": sorted(all_tags_set),
    }


def summary_batch(db: Session, asset_ids: list[int]) -> dict[str, dict[str, Any]]:
    ids = _clean_int_list(asset_ids, limit=200)
    if not ids:
        return {}
    rows = (
        db.query(GlobalAsset)
        .options(selectinload(GlobalAsset.variants))
        .filter(GlobalAsset.id.in_(ids))
        .all()
    )
    by_id = {row.id: row for row in rows}
    out: dict[str, dict[str, Any]] = {}
    for aid in ids:
        row = by_id.get(aid)
        if not row or row.deleted_at is not None:
            out[str(aid)] = {"id": aid, "deleted": True}
            continue
        variants_map: dict[str, dict[str, Any]] = {}
        for var in row.variants or []:
            variants_map[str(var.id)] = {
                "id": var.id,
                "name": var.name,
                "version": var.version,
                "primary_resource_id": var.primary_resource_id,
                "deleted": var.deleted_at is not None,
            }
        out[str(aid)] = {
            "id": row.id,
            "kind": row.kind,
            "name": row.name,
            "version": row.version,
            "primary_resource_id": row.primary_resource_id,
            "prompt_snippet": row.prompt_snippet,
            "deleted": False,
            "variants": variants_map,
        }
    return out


def get_asset(db: Session, asset_id: int) -> dict[str, Any]:
    return asset_out(_load_asset(db, asset_id, with_versions=True), include_versions=True)


def create_asset(
    db: Session,
    user_id: int,
    *,
    kind: str,
    name: str,
    aliases: list[str] | None = None,
    tags: list[str] | None = None,
    prompt_snippet: str = "",
    negative_prompt: str = "",
    extra_meta: dict[str, Any] | None = None,
    primary_resource_id: int | None = None,
    reference_resource_ids: list[int] | None = None,
    legacy_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    valid_kind = _validate_kind(kind)
    clean_name = str(name or "").strip()[:128]
    if not clean_name:
        raise GlobalAssetValidationError("资产名称不能为空")
    primary_rid = _ensure_resource(db, primary_resource_id)
    ref_rids = _clean_int_list(reference_resource_ids)
    for rid in ref_rids:
        _ensure_resource(db, rid)

    asset = GlobalAsset(
        kind=valid_kind,
        name=clean_name,
        aliases=_clean_str_list(aliases),
        tags=_clean_str_list(tags),
        prompt_snippet=str(prompt_snippet or "").strip(),
        negative_prompt=str(negative_prompt or "").strip(),
        extra_meta=dict(extra_meta or {}),
        primary_resource_id=primary_rid,
        reference_resource_ids=ref_rids,
        version=1,
        created_by=user_id,
        updated_by=user_id,
        legacy_source=legacy_source,
    )
    db.add(asset)
    db.flush()
    if primary_rid is not None:
        _record_adopt_version(db, asset, resource_id=primary_rid, user_id=user_id, purpose="initial")
    db.commit()
    invalidate_shared_resource_cache(db)
    return get_asset(db, asset.id)


def update_asset(
    db: Session,
    user_id: int,
    asset_id: int,
    *,
    kind: str | None = None,
    name: str | None = None,
    aliases: list[str] | None = None,
    tags: list[str] | None = None,
    prompt_snippet: str | None = None,
    negative_prompt: str | None = None,
    extra_meta: dict[str, Any] | None = None,
    primary_resource_id: int | None = None,
    clear_primary_resource: bool = False,
    reference_resource_ids: list[int] | None = None,
    bump_version: bool = False,
) -> dict[str, Any]:
    asset = _load_asset(db, asset_id, with_versions=True)
    primary_changed = False

    if kind is not None:
        asset.kind = _validate_kind(kind)
    if name is not None:
        clean_name = str(name).strip()[:128]
        if not clean_name:
            raise GlobalAssetValidationError("资产名称不能为空")
        asset.name = clean_name
    if aliases is not None:
        asset.aliases = _clean_str_list(aliases)
    if tags is not None:
        asset.tags = _clean_str_list(tags)
    if prompt_snippet is not None:
        asset.prompt_snippet = str(prompt_snippet).strip()
    if negative_prompt is not None:
        asset.negative_prompt = str(negative_prompt).strip()
    if extra_meta is not None:
        asset.extra_meta = dict(extra_meta)
    if reference_resource_ids is not None:
        clean_refs = _clean_int_list(reference_resource_ids)
        for rid in clean_refs:
            _ensure_resource(db, rid)
        asset.reference_resource_ids = clean_refs

    if clear_primary_resource:
        if asset.primary_resource_id is not None:
            asset.primary_resource_id = None
            primary_changed = True
    elif primary_resource_id is not None:
        new_rid = _ensure_resource(db, primary_resource_id)
        if new_rid != asset.primary_resource_id:
            asset.primary_resource_id = new_rid
            primary_changed = True
            if new_rid is not None:
                _record_adopt_version(db, asset, resource_id=new_rid, user_id=user_id, purpose="manual_adopt")

    if primary_changed or bump_version:
        asset.version = int(asset.version or 1) + 1
    asset.updated_by = user_id
    db.commit()
    invalidate_shared_resource_cache(db)
    return get_asset(db, asset.id)


def delete_asset(db: Session, user_id: int, asset_id: int) -> None:
    asset = _load_asset(db, asset_id, with_versions=False)
    asset.deleted_at = datetime.now(timezone.utc)
    asset.updated_by = user_id
    db.commit()
    invalidate_shared_resource_cache(db)


def create_variant(
    db: Session,
    user_id: int,
    asset_id: int,
    *,
    name: str,
    prompt_snippet: str = "",
    primary_resource_id: int | None = None,
    reference_resource_ids: list[int] | None = None,
    is_default: bool = False,
) -> dict[str, Any]:
    asset = _load_asset(db, asset_id, with_versions=False)
    clean_name = str(name or "").strip()[:128]
    if not clean_name:
        raise GlobalAssetValidationError("变体名称不能为空")
    primary_rid = _ensure_resource(db, primary_resource_id)
    ref_rids = _clean_int_list(reference_resource_ids)
    for rid in ref_rids:
        _ensure_resource(db, rid)

    if is_default:
        db.query(GlobalAssetVariant).filter(
            GlobalAssetVariant.asset_id == asset.id, GlobalAssetVariant.deleted_at.is_(None)
        ).update({"is_default": False}, synchronize_session=False)

    max_order = (
        db.query(func.max(GlobalAssetVariant.sort_order))
        .filter(GlobalAssetVariant.asset_id == asset.id)
        .scalar()
    ) or 0

    var = GlobalAssetVariant(
        asset_id=asset.id,
        name=clean_name,
        prompt_snippet=str(prompt_snippet or "").strip(),
        primary_resource_id=primary_rid,
        reference_resource_ids=ref_rids,
        version=1,
        is_default=bool(is_default),
        sort_order=int(max_order) + 1,
        created_by=user_id,
        updated_by=user_id,
    )
    db.add(var)
    db.flush()
    if primary_rid is not None:
        _record_adopt_version(
            db,
            asset,
            resource_id=primary_rid,
            user_id=user_id,
            variant_id=var.id,
            purpose="variant_initial",
            prompt=var.prompt_snippet or asset.prompt_snippet,
        )
    asset.updated_by = user_id
    db.commit()
    invalidate_shared_resource_cache(db)
    db.refresh(var)
    return variant_out(var)


def update_variant(
    db: Session,
    user_id: int,
    asset_id: int,
    variant_id: int,
    *,
    name: str | None = None,
    prompt_snippet: str | None = None,
    primary_resource_id: int | None = None,
    clear_primary_resource: bool = False,
    reference_resource_ids: list[int] | None = None,
    is_default: bool | None = None,
) -> dict[str, Any]:
    asset = _load_asset(db, asset_id, with_versions=False)
    var = (
        db.query(GlobalAssetVariant)
        .filter(
            GlobalAssetVariant.id == variant_id,
            GlobalAssetVariant.asset_id == asset.id,
            GlobalAssetVariant.deleted_at.is_(None),
        )
        .first()
    )
    if not var:
        raise GlobalAssetNotFoundError("资产变体不存在")

    primary_changed = False
    if name is not None:
        clean_name = str(name).strip()[:128]
        if not clean_name:
            raise GlobalAssetValidationError("变体名称不能为空")
        var.name = clean_name
    if prompt_snippet is not None:
        var.prompt_snippet = str(prompt_snippet).strip()
    if reference_resource_ids is not None:
        clean_refs = _clean_int_list(reference_resource_ids)
        for rid in clean_refs:
            _ensure_resource(db, rid)
        var.reference_resource_ids = clean_refs
    if is_default is not None:
        if is_default:
            db.query(GlobalAssetVariant).filter(
                GlobalAssetVariant.asset_id == asset.id, GlobalAssetVariant.deleted_at.is_(None)
            ).update({"is_default": False}, synchronize_session=False)
        var.is_default = bool(is_default)

    if clear_primary_resource:
        if var.primary_resource_id is not None:
            var.primary_resource_id = None
            primary_changed = True
    elif primary_resource_id is not None:
        new_rid = _ensure_resource(db, primary_resource_id)
        if new_rid != var.primary_resource_id:
            var.primary_resource_id = new_rid
            primary_changed = True
            if new_rid is not None:
                _record_adopt_version(
                    db,
                    asset,
                    resource_id=new_rid,
                    user_id=user_id,
                    variant_id=var.id,
                    purpose="manual_adopt",
                    prompt=var.prompt_snippet or asset.prompt_snippet,
                )

    if primary_changed:
        var.version = int(var.version or 1) + 1
    var.updated_by = user_id
    asset.updated_by = user_id
    db.commit()
    invalidate_shared_resource_cache(db)
    db.refresh(var)
    return variant_out(var)


def delete_variant(db: Session, user_id: int, asset_id: int, variant_id: int) -> None:
    asset = _load_asset(db, asset_id, with_versions=False)
    var = (
        db.query(GlobalAssetVariant)
        .filter(
            GlobalAssetVariant.id == variant_id,
            GlobalAssetVariant.asset_id == asset.id,
            GlobalAssetVariant.deleted_at.is_(None),
        )
        .first()
    )
    if not var:
        raise GlobalAssetNotFoundError("资产变体不存在")
    var.deleted_at = datetime.now(timezone.utc)
    var.updated_by = user_id
    asset.updated_by = user_id
    db.commit()
    invalidate_shared_resource_cache(db)


def add_version(
    db: Session,
    user_id: int,
    asset_id: int,
    *,
    resource_id: int,
    variant_id: int | None = None,
    source_task_id: int | None = None,
    purpose: str = "manual_adopt",
    prompt: str = "",
    generation_snapshot: dict[str, Any] | None = None,
    adopt: bool = False,
) -> dict[str, Any]:
    asset = _load_asset(db, asset_id, with_versions=False)
    rid = _ensure_resource(db, resource_id)
    if rid is None:
        raise GlobalAssetValidationError("缺少素材 ID")
    target_var: GlobalAssetVariant | None = None
    if variant_id is not None:
        target_var = (
            db.query(GlobalAssetVariant)
            .filter(
                GlobalAssetVariant.id == variant_id,
                GlobalAssetVariant.asset_id == asset.id,
                GlobalAssetVariant.deleted_at.is_(None),
            )
            .first()
        )
        if not target_var:
            raise GlobalAssetNotFoundError("目标资产变体不存在")

    max_no = (
        db.query(func.max(GlobalAssetVersion.version_no))
        .filter(GlobalAssetVersion.asset_id == asset.id)
        .scalar()
    ) or 0
    ver = GlobalAssetVersion(
        asset_id=asset.id,
        variant_id=variant_id,
        version_no=int(max_no) + 1,
        resource_id=rid,
        source_task_id=source_task_id,
        purpose=str(purpose or "manual_adopt")[:32],
        prompt=str(prompt or "").strip(),
        generation_snapshot=dict(generation_snapshot or {}),
        is_current=False,
        created_by=user_id,
    )
    db.add(ver)
    db.flush()
    if adopt:
        return adopt_version(db, user_id, asset.id, ver.id)
    db.commit()
    invalidate_shared_resource_cache(db)
    return get_asset(db, asset.id)


def adopt_version(db: Session, user_id: int, asset_id: int, version_id: int) -> dict[str, Any]:
    asset = _load_asset(db, asset_id, with_versions=True)
    ver = (
        db.query(GlobalAssetVersion)
        .filter(GlobalAssetVersion.id == version_id, GlobalAssetVersion.asset_id == asset.id)
        .first()
    )
    if not ver or not ver.resource_id:
        raise GlobalAssetNotFoundError("目标版本不存在或缺少图片资源")

    scope_q = db.query(GlobalAssetVersion).filter(GlobalAssetVersion.asset_id == asset.id)
    if ver.variant_id is None:
        scope_q = scope_q.filter(GlobalAssetVersion.variant_id.is_(None))
    else:
        scope_q = scope_q.filter(GlobalAssetVersion.variant_id == ver.variant_id)
    scope_q.update({"is_current": False}, synchronize_session=False)
    ver.is_current = True

    if ver.variant_id is not None:
        var = (
            db.query(GlobalAssetVariant)
            .filter(
                GlobalAssetVariant.id == ver.variant_id,
                GlobalAssetVariant.asset_id == asset.id,
                GlobalAssetVariant.deleted_at.is_(None),
            )
            .first()
        )
        if not var:
            raise GlobalAssetNotFoundError("版本所属变体已被删除")
        var.primary_resource_id = ver.resource_id
        var.version = int(var.version or 1) + 1
        var.updated_by = user_id
    else:
        asset.primary_resource_id = ver.resource_id
        asset.version = int(asset.version or 1) + 1

    asset.updated_by = user_id
    db.commit()
    invalidate_shared_resource_cache(db)
    return get_asset(db, asset.id)


def capture_from_resource(
    db: Session,
    user_id: int,
    *,
    resource_id: int,
    mode: str,
    kind: str = "character",
    name: str = "",
    prompt_snippet: str = "",
    tags: list[str] | None = None,
    target_asset_id: int | None = None,
    variant_name: str = "",
) -> dict[str, Any]:
    """从画布图片节点反向入库：新建资产 / 追加造型变体 / 追加参考图 / 替换主图。"""
    rid = _ensure_resource(db, resource_id)
    if rid is None:
        raise GlobalAssetValidationError("缺少有效图片资源 ID")
    m = str(mode or "").strip()
    if m == "new_asset":
        return create_asset(
            db,
            user_id,
            kind=kind,
            name=name,
            tags=tags,
            prompt_snippet=prompt_snippet,
            primary_resource_id=rid,
        )
    if not target_asset_id:
        raise GlobalAssetValidationError("请指定要更新的目标资产")
    asset = _load_asset(db, target_asset_id, with_versions=False)

    if m == "replace_primary":
        return update_asset(
            db,
            user_id,
            asset.id,
            primary_resource_id=rid,
            prompt_snippet=prompt_snippet.strip() if prompt_snippet and not asset.prompt_snippet else None,
        )
    if m == "append_reference":
        refs = _clean_int_list([*(asset.reference_resource_ids or []), rid])
        add_version(
            db,
            user_id,
            asset.id,
            resource_id=rid,
            purpose="canvas_capture",
            prompt=prompt_snippet,
            adopt=False,
        )
        return update_asset(db, user_id, asset.id, reference_resource_ids=refs)
    if m == "add_variant":
        vname = str(variant_name or name or "").strip()[:128]
        if not vname:
            raise GlobalAssetValidationError("请填写造型/状态变体名称")
        create_variant(
            db,
            user_id,
            asset.id,
            name=vname,
            prompt_snippet=prompt_snippet,
            primary_resource_id=rid,
        )
        return get_asset(db, asset.id)
    raise GlobalAssetValidationError("不支持的入库模式")


def get_prompt_templates(db: Session) -> dict[str, str]:
    setting = db.get(Setting, PROMPT_TEMPLATE_SETTING_KEY)
    stored = setting.value if (setting and isinstance(setting.value, dict)) else {}
    out = dict(DEFAULT_PROMPT_TEMPLATES)
    for k in DEFAULT_PROMPT_TEMPLATES:
        val = stored.get(k)
        if isinstance(val, str) and val.strip():
            out[k] = val
    return out


def save_prompt_templates(db: Session, patch: dict[str, str]) -> dict[str, str]:
    merged = get_prompt_templates(db)
    for k in DEFAULT_PROMPT_TEMPLATES:
        if k in patch and isinstance(patch[k], str):
            val = patch[k].strip()
            merged[k] = val or DEFAULT_PROMPT_TEMPLATES[k]
    setting = db.get(Setting, PROMPT_TEMPLATE_SETTING_KEY)
    if setting:
        setting.value = merged
    else:
        db.add(Setting(key=PROMPT_TEMPLATE_SETTING_KEY, value=merged))
    db.commit()
    return merged


def _valid_resource_id(db: Session, resource_id: int | None) -> int | None:
    if not resource_id:
        return None
    res = db.get(Resource, int(resource_id))
    if not res or res.deleted_at is not None:
        return None
    return res.id


def _valid_resource_ids(db: Session, ids: list[int] | None) -> list[int]:
    out: list[int] = []
    for rid in _clean_int_list(ids):
        valid = _valid_resource_id(db, rid)
        if valid:
            out.append(valid)
    return out


def _existing_legacy_keys(db: Session) -> set[tuple[str, int]]:
    rows = db.query(GlobalAsset.legacy_source).filter(GlobalAsset.deleted_at.is_(None)).all()
    keys: set[tuple[str, int]] = set()
    for (src,) in rows:
        if isinstance(src, dict) and src.get("type") and src.get("source_id"):
            try:
                keys.add((str(src["type"]), int(src["source_id"])))
            except (TypeError, ValueError):
                continue
    return keys


def preview_legacy_drama_assets(db: Session, user_id: int, is_admin: bool = False) -> dict[str, Any]:
    proj_q = db.query(ShortDramaProject).filter(ShortDramaProject.deleted_at.is_(None))
    if not is_admin:
        proj_q = proj_q.filter(ShortDramaProject.owner_id == user_id)
    projects = proj_q.order_by(ShortDramaProject.updated_at.desc(), ShortDramaProject.id.desc()).all()
    imported = _existing_legacy_keys(db)

    result_projects: list[dict[str, Any]] = []
    for proj in projects:
        chars = (
            db.query(Character)
            .options(selectinload(Character.variants))
            .filter(Character.project_id == proj.id)
            .order_by(Character.id.asc())
            .all()
        )
        locs = db.query(Location).filter(Location.project_id == proj.id).order_by(Location.id.asc()).all()
        props = db.query(Prop).filter(Prop.project_id == proj.id).order_by(Prop.id.asc()).all()
        if not chars and not locs and not props:
            continue
        result_projects.append({
            "project_id": proj.id,
            "project_name": proj.name,
            "characters": [
                {
                    "id": c.id,
                    "name": c.name,
                    "summary": (c.appearance or c.identity or "")[:120],
                    "primary_resource_id": c.primary_resource_id,
                    "variant_count": len(c.variants or []),
                    "already_imported": ("character", c.id) in imported,
                }
                for c in chars
            ],
            "locations": [
                {
                    "id": l.id,
                    "name": l.name,
                    "summary": (l.description or l.spatial_layout or "")[:120],
                    "primary_resource_id": l.primary_resource_id,
                    "already_imported": ("location", l.id) in imported,
                }
                for l in locs
            ],
            "props": [
                {
                    "id": p.id,
                    "name": p.name,
                    "summary": (p.description or p.appearance or "")[:120],
                    "primary_resource_id": p.resource_id,
                    "already_imported": ("prop", p.id) in imported,
                }
                for p in props
            ],
        })
    return {"projects": result_projects}


def import_legacy_drama_assets(
    db: Session,
    user_id: int,
    *,
    is_admin: bool = False,
    character_ids: list[int] | None = None,
    location_ids: list[int] | None = None,
    prop_ids: list[int] | None = None,
) -> dict[str, Any]:
    imported_keys = _existing_legacy_keys(db)
    created_items: list[dict[str, Any]] = []
    skipped = 0

    for cid in _clean_int_list(character_ids, limit=200):
        if ("character", cid) in imported_keys:
            skipped += 1
            continue
        ch = db.query(Character).options(selectinload(Character.variants)).filter(Character.id == cid).first()
        if not ch:
            continue
        proj = db.get(ShortDramaProject, ch.project_id)
        if not proj or proj.deleted_at is not None or (not is_admin and proj.owner_id != user_id):
            continue
        primary_rid = _valid_resource_id(db, ch.primary_resource_id)
        refs = _valid_resource_ids(db, ch.reference_resource_ids)
        created = create_asset(
            db,
            user_id,
            kind="character",
            name=ch.name,
            aliases=list(ch.aliases or []),
            tags=[proj.name] if proj.name else [],
            prompt_snippet=(ch.appearance or ch.identity or "").strip(),
            negative_prompt=", ".join(ch.negative_traits or []),
            extra_meta={
                "identity": ch.identity or "",
                "age_appearance": ch.age_appearance or "",
                "personality": ch.personality or "",
                "legacy_project": proj.name,
            },
            primary_resource_id=primary_rid,
            reference_resource_ids=refs,
            legacy_source={"type": "character", "source_id": ch.id, "project_id": proj.id},
        )
        for v in ch.variants or []:
            v_primary = _valid_resource_id(db, v.primary_resource_id)
            v_refs = _valid_resource_ids(db, v.reference_resource_ids)
            v_prompt = "，".join(part for part in (v.description, v.wardrobe, v.hairstyle, v.makeup) if part)
            create_variant(
                db,
                user_id,
                created["id"],
                name=v.name,
                prompt_snippet=v_prompt,
                primary_resource_id=v_primary,
                reference_resource_ids=v_refs,
                is_default=bool(v.is_default),
            )
        imported_keys.add(("character", cid))
        created_items.append(get_asset(db, created["id"]))

    for lid in _clean_int_list(location_ids, limit=200):
        if ("location", lid) in imported_keys:
            skipped += 1
            continue
        loc = db.get(Location, lid)
        if not loc:
            continue
        proj = db.get(ShortDramaProject, loc.project_id)
        if not proj or proj.deleted_at is not None or (not is_admin and proj.owner_id != user_id):
            continue
        prompt = "\n".join(p for p in (loc.description, loc.spatial_layout, loc.time_weather, loc.lighting) if p)
        created = create_asset(
            db,
            user_id,
            kind="scene",
            name=loc.name,
            tags=[proj.name] if proj.name else [],
            prompt_snippet=prompt.strip(),
            extra_meta={
                "color_palette": list(loc.color_palette or []),
                "fixed_objects": list(loc.fixed_objects or []),
                "legacy_project": proj.name,
            },
            primary_resource_id=_valid_resource_id(db, loc.primary_resource_id),
            reference_resource_ids=_valid_resource_ids(db, loc.reference_resource_ids),
            legacy_source={"type": "location", "source_id": loc.id, "project_id": proj.id},
        )
        imported_keys.add(("location", lid))
        created_items.append(created)

    for pid in _clean_int_list(prop_ids, limit=200):
        if ("prop", pid) in imported_keys:
            skipped += 1
            continue
        prop = db.get(Prop, pid)
        if not prop:
            continue
        proj = db.get(ShortDramaProject, prop.project_id)
        if not proj or proj.deleted_at is not None or (not is_admin and proj.owner_id != user_id):
            continue
        prompt = "\n".join(p for p in (prop.description, prop.appearance) if p)
        created = create_asset(
            db,
            user_id,
            kind="prop",
            name=prop.name,
            tags=[proj.name] if proj.name else [],
            prompt_snippet=prompt.strip(),
            extra_meta={
                "appearance_scope": prop.appearance_scope or "",
                "continuity_note": prop.continuity_note or "",
                "legacy_project": proj.name,
            },
            primary_resource_id=_valid_resource_id(db, prop.resource_id),
            reference_resource_ids=_valid_resource_ids(db, prop.reference_resource_ids),
            legacy_source={"type": "prop", "source_id": prop.id, "project_id": proj.id},
        )
        imported_keys.add(("prop", pid))
        created_items.append(created)

    return {
        "imported_count": len(created_items),
        "skipped_count": skipped,
        "items": created_items,
    }
