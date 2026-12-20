"""Universal AI Prompt Assist API (/api/v2/prompt-assist/*)."""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.core.deps import CurrentUser, DBSession
from app.services.prompt_assist_service import (
    DEFAULT_VIDEO_STYLE,
    PromptDraft,
    VIDEO_PROMPT_STYLES,
    list_enabled_models,
    window_plan,
    write_prompt_sync,
)

router = APIRouter(prefix="/prompt-assist", tags=["prompt-assist"])


@router.get("/models")
def prompt_assist_models(user: CurrentUser, db: DBSession):
    return {
        "models": list_enabled_models(db),
        "video_styles": [
            {"value": key, **meta}
            for key, meta in VIDEO_PROMPT_STYLES.items()
        ],
        "default_video_style": DEFAULT_VIDEO_STYLE,
    }


@router.get("/windows")
def prompt_assist_windows(user: CurrentUser, seconds: int = Query(ge=1, le=30)):
    return window_plan(seconds)


@router.post("/write")
def prompt_assist_write(body: PromptDraft, user: CurrentUser, db: DBSession):
    return write_prompt_sync(db, user.id, body, strict_mode=False)
