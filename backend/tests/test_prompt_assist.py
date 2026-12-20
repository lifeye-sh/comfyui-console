"""Tests for standalone Prompt Assist service, video style rules, and async queue hooks."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.db import SessionLocal
from app.models import Batch, GenerationType, Resource, Task, User, Workflow, WorkflowVersion
from app.models.ai import AIProviderConfig
from app.services import batch_service
from app.services.prompt_assist_service import (
    DEFAULT_VIDEO_STYLE,
    PromptAssistError,
    PromptDraft,
    apply_task_prompt_assist,
    normalize_mode,
    prompt_rules,
    requested_windows,
)
from app.short_drama.ai_service import encrypt_api_key


def test_video_prompt_styles_rules_and_default():
    # Default video style must be H3
    draft_default = PromptDraft(provider_id=1, mode="i2v", draft="女孩在雨中转身微笑", seconds=5)
    assert draft_default.video_style == DEFAULT_VIDEO_STYLE == "h3"
    rules_h3, sections_h3 = prompt_rules(draft_default)
    assert "MiniMax H3" in rules_h3
    assert "integrated_multimodal_description" in sections_h3

    # Seedance style: no H3 sections, windows > 1 rejected
    draft_seedance = PromptDraft(provider_id=1, mode="i2v", video_style="seedance", draft="女孩在雨中转身微笑", seconds=8)
    rules_sd, sections_sd = prompt_rules(draft_seedance)
    assert "Seedance" in rules_sd
    assert sections_sd == ()
    with pytest.raises(HTTPException) as exc:
        requested_windows(PromptDraft(provider_id=1, mode="i2v", video_style="seedance", draft="测试", seconds=12, windows=2))
    assert exc.value.status_code == 422

    # WAN style: high-density visual motion, no H3 sections
    draft_wan = PromptDraft(provider_id=1, mode="t2v", video_style="wan", draft="汽车驶过霓虹雨夜街头", seconds=5)
    rules_wan, sections_wan = prompt_rules(draft_wan)
    assert "Wan 2.1" in rules_wan
    assert sections_wan == ()

    # General video style: clean natural video prompt
    draft_gen = PromptDraft(provider_id=1, mode="video_workflow", video_style="general", draft="镜头拉远看城市夜景", seconds=5)
    rules_gen, sections_gen = prompt_rules(draft_gen)
    assert "电影级视频" in rules_gen
    assert sections_gen == ()


def test_normalize_mode_infers_custom_generation_types():
    assert normalize_mode("i2v") == "i2v"
    assert normalize_mode("custom_img2vid_v2", media_type="video") == "i2v"
    assert normalize_mode("custom_brand_new", media_type="video") == "video_workflow"
    assert normalize_mode("custom_brand_new", media_type="image") == "image_workflow"
    assert normalize_mode("custom_brand_new", media_type="audio") == "audio"


def test_apply_task_prompt_assist_dual_record_and_idempotency():
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        assert user is not None

        ai_cfg = AIProviderConfig(
            name=f"pa-test-{uuid4().hex[:8]}",
            base_url="https://example.invalid/v1",
            api_key_encrypted=encrypt_api_key("mock-key"),
            model="test-vision-llm",
            max_tokens=2048,
            timeout_seconds=30,
            enabled=True,
            is_default=False,
        )
        db.add(ai_cfg)
        img = Resource(
            owner_id=user.id,
            storage_key=f"test/{uuid4().hex}.png",
            filename="hero.png",
            size=1024,
            media_type="image",
            mime="image/png",
            direction="input",
        )
        db.add(img)
        gt = db.query(GenerationType).filter_by(code="i2v").first()
        batch = Batch(name="pa-test-batch", user_id=user.id, generation_type_id=gt.id if gt else None)
        db.add(batch)
        db.flush()

        task = Task(
            batch_id=batch.id,
            row_no=0,
            user_id=user.id,
            generation_type_id=gt.id if gt else None,
            status="PENDING",
            params={
                "prompt": "女孩微笑转头",
                "image": img.id,
                "duration": 5,
                "__prompt_assist": {
                    "enabled": True,
                    "provider_id": ai_cfg.id,
                    "language": "中文",
                    "video_style": "seedance",
                    "use_images": True,
                    "mode": "i2v",
                },
            },
        )
        db.add(task)
        db.commit()

        calls: list[dict] = []

        def fake_post(url, **kwargs):
            calls.append(kwargs["json"])
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={"choices": [{"message": {"content": "Seedance 风格：镜头缓慢推进，女孩在柔光中自然微笑转头。"}}]},
            )

        schema = [
            {"key": "image", "type": "image", "required": True},
            {"key": "prompt", "type": "textarea", "required": True},
        ]
        res = apply_task_prompt_assist(
            db,
            task,
            execution_provider="comfyui",
            param_schema=schema,
            http_post=fake_post,
            frame_sampler=lambda r: [f"data:image/jpeg;base64,fake-{r.id}"],
        )
        assert res is not None
        assert len(calls) == 1
        assert "Seedance" in calls[0]["messages"][0]["content"]
        # Image was included in multimodal message
        assert isinstance(calls[0]["messages"][1]["content"], list)
        assert task.params["__original_prompt"] == "女孩微笑转头"
        assert "Seedance 风格" in task.params["prompt"]
        assert task.params["__prompt_assist"]["applied"] is True
        assert task.params["__prompt_assist_meta"]["video_style"] == "seedance"
        assert task.params["__prompt_assist_meta"]["image_ids"] == [img.id]

        # Idempotent: calling again does not call LLM a second time
        second = apply_task_prompt_assist(db, task, execution_provider="comfyui", param_schema=schema, http_post=fake_post)
        assert second is None
        assert len(calls) == 1


def test_apply_task_prompt_assist_fails_fast_on_llm_error():
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        ai_cfg = AIProviderConfig(
            name=f"pa-fail-{uuid4().hex[:8]}",
            base_url="https://example.invalid/v1",
            api_key_encrypted=encrypt_api_key("mock-key"),
            model="test-fail-llm",
            max_tokens=1024,
            timeout_seconds=10,
            enabled=True,
            is_default=False,
        )
        db.add(ai_cfg)
        batch = Batch(name="pa-fail-batch", user_id=user.id)
        db.add(batch)
        db.flush()
        task = Task(
            batch_id=batch.id,
            row_no=0,
            user_id=user.id,
            status="PENDING",
            params={
                "prompt": "原始草稿",
                "__prompt_assist": {
                    "enabled": True,
                    "provider_id": ai_cfg.id,
                    "language": "中文",
                    "video_style": "wan",
                    "use_images": False,
                    "mode": "t2v",
                },
            },
        )
        db.add(task)
        db.commit()

        def failing_post(url, **kwargs):
            return httpx.Response(500, request=httpx.Request("POST", url), text="upstream error")

        with pytest.raises(PromptAssistError) as exc:
            apply_task_prompt_assist(db, task, execution_provider="comfyui", prompt_key="prompt", http_post=failing_post)
        assert "AI 自动写词失败" in str(exc.value)
        assert task.params["prompt"] == "原始草稿"
        assert not task.params["__prompt_assist"].get("applied")


def test_submit_batch_preserves_prompt_assist_and_allows_empty_prompt_with_image():
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        gt = db.query(GenerationType).filter_by(code="i2v").first()
        wf = Workflow(name=f"pa-wf-{uuid4().hex[:8]}", generation_type_id=gt.id if gt else None)
        db.add(wf)
        db.flush()
        wv = WorkflowVersion(
            workflow_id=wf.id,
            version=1,
            api_json={"1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}}},
            param_schema=[
                {"key": "image", "type": "image", "required": True},
                {"key": "prompt", "type": "textarea", "required": True},
            ],
        )
        db.add(wv)
        img = Resource(
            owner_id=user.id,
            storage_key=f"test/{uuid4().hex}.png",
            filename="shot.png",
            size=512,
            media_type="image",
            mime="image/png",
            direction="input",
        )
        db.add(img)
        db.flush()

        batch = Batch(name="pa-comfy-batch", user_id=user.id, generation_type_id=gt.id if gt else None, workflow_version_id=wv.id)
        db.add(batch)
        db.flush()
        task = Task(
            batch_id=batch.id,
            row_no=0,
            user_id=user.id,
            generation_type_id=gt.id if gt else None,
            workflow_version_id=wv.id,
            status="DRAFT",
            params={
                "image": img.id,
                "prompt": "",
                "__prompt_assist": {
                    "enabled": True,
                    "provider_id": 0,
                    "language": "中文",
                    "video_style": "h3",
                    "use_images": True,
                    "mode": "i2v",
                },
            },
        )
        db.add(task)
        db.commit()

        result = batch_service.submit_batch(db, batch)
        assert result["enqueued"] == 1 and result["invalid"] == 0
        db.refresh(task)
        assert task.status == "PENDING"
        assert task.params["__prompt_assist"]["enabled"] is True
        assert task.params["__prompt_assist"]["video_style"] == "h3"
