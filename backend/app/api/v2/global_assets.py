"""全站共享角色库与场景道具库 API（/api/v2/global-assets）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.core.deps import CurrentUser, DBSession
from app.services import global_asset_service as svc

router = APIRouter(prefix="/global-assets", tags=["v2-global-assets"])


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, svc.GlobalAssetNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, svc.GlobalAssetValidationError):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


class GlobalAssetCreateIn(BaseModel):
    kind: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    prompt_snippet: str = ""
    negative_prompt: str = ""
    extra_meta: dict[str, Any] = Field(default_factory=dict)
    primary_resource_id: int | None = None
    reference_resource_ids: list[int] = Field(default_factory=list)


class GlobalAssetPatchIn(BaseModel):
    kind: str | None = None
    name: str | None = None
    aliases: list[str] | None = None
    tags: list[str] | None = None
    prompt_snippet: str | None = None
    negative_prompt: str | None = None
    extra_meta: dict[str, Any] | None = None
    primary_resource_id: int | None = None
    clear_primary_resource: bool = False
    reference_resource_ids: list[int] | None = None
    bump_version: bool = False


class GlobalAssetVariantCreateIn(BaseModel):
    name: str
    prompt_snippet: str = ""
    primary_resource_id: int | None = None
    reference_resource_ids: list[int] = Field(default_factory=list)
    is_default: bool = False


class GlobalAssetVariantPatchIn(BaseModel):
    name: str | None = None
    prompt_snippet: str | None = None
    primary_resource_id: int | None = None
    clear_primary_resource: bool = False
    reference_resource_ids: list[int] | None = None
    is_default: bool | None = None


class GlobalAssetVersionCreateIn(BaseModel):
    resource_id: int
    variant_id: int | None = None
    source_task_id: int | None = None
    purpose: str = "manual_adopt"
    prompt: str = ""
    generation_snapshot: dict[str, Any] = Field(default_factory=dict)
    adopt: bool = False


class CaptureFromResourceIn(BaseModel):
    resource_id: int
    mode: str  # new_asset | add_variant | append_reference | replace_primary
    kind: str = "character"
    name: str = ""
    prompt_snippet: str = ""
    tags: list[str] = Field(default_factory=list)
    target_asset_id: int | None = None
    variant_name: str = ""


class PromptTemplatesIn(BaseModel):
    character_turnaround: str | None = None
    character_portrait: str | None = None
    scene_concept: str | None = None
    prop_concept: str | None = None


class ImportLegacyDramaIn(BaseModel):
    character_ids: list[int] = Field(default_factory=list)
    location_ids: list[int] = Field(default_factory=list)
    prop_ids: list[int] = Field(default_factory=list)


@router.get("")
def list_global_assets(
    user: CurrentUser,
    db: DBSession,
    kind: str | None = Query(default=None),
    q: str | None = Query(default=None),
    tag: str | None = Query(default=None),
) -> dict[str, Any]:
    return svc.list_assets(db, kind=kind, q=q, tag=tag)


@router.get("/summary-batch")
def summary_batch(
    user: CurrentUser,
    db: DBSession,
    ids: str = Query(default=""),
) -> dict[str, Any]:
    parsed: list[int] = []
    for part in ids.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            parsed.append(int(part))
        except ValueError:
            continue
    return {"items": svc.summary_batch(db, parsed)}


@router.get("/templates")
def get_templates(user: CurrentUser, db: DBSession) -> dict[str, str]:
    return svc.get_prompt_templates(db)


@router.put("/templates")
def put_templates(body: PromptTemplatesIn, user: CurrentUser, db: DBSession) -> dict[str, str]:
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    return svc.save_prompt_templates(db, patch)


@router.get("/legacy-drama-preview")
def legacy_drama_preview(user: CurrentUser, db: DBSession) -> dict[str, Any]:
    return svc.preview_legacy_drama_assets(db, user.id, is_admin=user.role == "admin")


@router.post("/import-legacy-drama")
def import_legacy_drama(body: ImportLegacyDramaIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    return svc.import_legacy_drama_assets(
        db,
        user.id,
        is_admin=user.role == "admin",
        character_ids=body.character_ids,
        location_ids=body.location_ids,
        prop_ids=body.prop_ids,
    )


@router.post("/from-resource", status_code=201)
def capture_from_resource(body: CaptureFromResourceIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    try:
        return svc.capture_from_resource(
            db,
            user.id,
            resource_id=body.resource_id,
            mode=body.mode,
            kind=body.kind,
            name=body.name,
            prompt_snippet=body.prompt_snippet,
            tags=body.tags,
            target_asset_id=body.target_asset_id,
            variant_name=body.variant_name,
        )
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc


@router.post("", status_code=201)
def create_global_asset(body: GlobalAssetCreateIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    try:
        return svc.create_asset(db, user.id, **body.model_dump())
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc


@router.get("/{asset_id}")
def get_global_asset(asset_id: int, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    try:
        return svc.get_asset(db, asset_id)
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc


@router.patch("/{asset_id}")
def update_global_asset(asset_id: int, body: GlobalAssetPatchIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    try:
        return svc.update_asset(db, user.id, asset_id, **body.model_dump())
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc


@router.delete("/{asset_id}", status_code=204, response_model=None)
def delete_global_asset(asset_id: int, user: CurrentUser, db: DBSession) -> None:
    try:
        svc.delete_asset(db, user.id, asset_id)
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc


@router.post("/{asset_id}/variants", status_code=201)
def create_variant(asset_id: int, body: GlobalAssetVariantCreateIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    try:
        return svc.create_variant(db, user.id, asset_id, **body.model_dump())
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc


@router.patch("/{asset_id}/variants/{variant_id}")
def update_variant(
    asset_id: int, variant_id: int, body: GlobalAssetVariantPatchIn, user: CurrentUser, db: DBSession
) -> dict[str, Any]:
    try:
        return svc.update_variant(db, user.id, asset_id, variant_id, **body.model_dump())
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc


@router.delete("/{asset_id}/variants/{variant_id}", status_code=204, response_model=None)
def delete_variant(asset_id: int, variant_id: int, user: CurrentUser, db: DBSession) -> None:
    try:
        svc.delete_variant(db, user.id, asset_id, variant_id)
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc


@router.post("/{asset_id}/versions", status_code=201)
def add_version(asset_id: int, body: GlobalAssetVersionCreateIn, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    try:
        return svc.add_version(db, user.id, asset_id, **body.model_dump())
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc


@router.post("/{asset_id}/versions/{version_id}/adopt")
def adopt_version(asset_id: int, version_id: int, user: CurrentUser, db: DBSession) -> dict[str, Any]:
    try:
        return svc.adopt_version(db, user.id, asset_id, version_id)
    except svc.GlobalAssetError as exc:
        raise _translate(exc) from exc
