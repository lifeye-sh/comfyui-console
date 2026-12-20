from __future__ import annotations

from uuid import uuid4

from app.db import SessionLocal
from app.models import Resource, Task, User, Workflow, WorkflowVersion
from app.models.ai import TelaConnection
from app.schemas.schemas import BatchCreateIn, BatchRowIn
from app.services import batch_service, generation_type_service
from app.short_drama.ai_service import encrypt_api_key
from app.storage.local_fs import get_storage


def _make_resource(db, owner_id: int, media_type: str, filename: str, data: bytes) -> Resource:
    key = f"resources/tests/{uuid4().hex}_{filename}"
    get_storage().save_bytes(data, key)
    item = Resource(
        owner_id=owner_id,
        filename=filename,
        storage_key=key,
        media_type=media_type,
        mime="video/mp4" if media_type == "video" else "image/png",
        size=len(data),
        direction="input",
    )
    db.add(item)
    db.flush()
    return item


def test_menu_tree_reports_video_workflow_input_and_tela_flags():
    with SessionLocal() as db:
        ref_type = generation_type_service.get_type_by_code(db, "reference")
        i2v_type = generation_type_service.get_type_by_code(db, "i2v")
        assert ref_type is not None and i2v_type is not None

        # Attach a workflow WITH a video parameter under `reference`,
        # and a workflow WITHOUT a video parameter under `i2v`.
        wf_video = Workflow(
            name=f"test-video-in-{uuid4().hex[:6]}",
            media_type="video",
            generation_type_id=ref_type.id,
            status="active",
        )
        db.add(wf_video)
        db.flush()
        ver_video = WorkflowVersion(
            workflow_id=wf_video.id,
            version=1,
            api_json={"1": {"class_type": "VHS_LoadVideo", "inputs": {"video": "demo.mp4"}}},
            param_schema=[{"key": "ref_video", "type": "video", "label": "参考视频", "required": True}],
            output_mapping={},
        )
        db.add(ver_video)
        db.flush()
        wf_video.current_version_id = ver_video.id

        wf_img = Workflow(
            name=f"test-img-only-{uuid4().hex[:6]}",
            media_type="video",
            generation_type_id=i2v_type.id,
            status="active",
        )
        db.add(wf_img)
        db.flush()
        ver_img = WorkflowVersion(
            workflow_id=wf_img.id,
            version=1,
            api_json={"1": {"class_type": "LoadImage", "inputs": {"image": "demo.png"}}},
            param_schema=[{"key": "input_image", "type": "image", "label": "首帧", "required": True}],
            output_mapping={},
        )
        db.add(ver_img)
        db.flush()
        wf_img.current_version_id = ver_img.id
        db.commit()

        menu = generation_type_service.menu_tree(db)
        all_items = {item["code"]: item for items in menu.values() for item in items}

        assert all_items["reference"]["has_video_workflow"] is True
        assert all_items["reference"]["has_single_video_workflow"] is True
        assert all_items["i2v"]["has_image_workflow"] is True
        assert all_items["i2v"]["has_video_workflow"] is False
        assert all_items["i2v"]["tela_supports_image"] is True
        assert all_items["i2v"]["tela_supports_video"] is False
        assert all_items["person_replace"]["tela_supports_video"] is True
        assert all_items["video_inpaint"]["tela_supports_video"] is True
        assert all_items["ref_image"]["tela_supports_image"] is True


def test_asset_library_batch_submission_for_tela_and_comfy_video():
    station_id = None
    try:
        with SessionLocal() as db:
            user = db.query(User).filter_by(role="admin").first()
            station = TelaConnection(
                name=f"asset-tela-{uuid4().hex[:6]}",
                endpoint="http://127.0.0.1:17890/mcp",
                token_encrypted=encrypt_api_key("mock-token"),
                enabled=True,
            )
            db.add(station)
            db.flush()
            station_id = station.id

            img1 = _make_resource(db, user.id, "image", "role.png", b"img1")
            vid1 = _make_resource(db, user.id, "video", "clip1.mp4", b"\x00\x00\x00\x18ftypmp42")
            vid2 = _make_resource(db, user.id, "video", "clip2.mp4", b"\x00\x00\x00\x18ftypmp42")

            # 1) Submit Tela person_replace batch across multiple videos
            pr_type = generation_type_service.get_type_by_code(db, "person_replace")
            assert pr_type is not None
            tela_batch = batch_service.create_batch(
                db,
                BatchCreateIn(
                    name="素材库视频批量换人",
                    generation_type_id=pr_type.id,
                    rows=[
                        BatchRowIn(
                            row_no=0,
                            generation_type_id=pr_type.id,
                            params={
                                "__execution_provider": "tela",
                                "__provider_config_id": station.id,
                                "mode": "person_replace",
                                "media_ids": [vid1.id, img1.id],
                                "prompt": "替换主角衣服",
                                "aspect": "16:9",
                                "megapixels": "0.5",
                                "swap_engine": "ref2va",
                                "duration_mode": "preview_5s",
                            },
                        ),
                        BatchRowIn(
                            row_no=1,
                            generation_type_id=pr_type.id,
                            params={
                                "__execution_provider": "tela",
                                "__provider_config_id": station.id,
                                "mode": "person_replace",
                                "media_ids": [vid2.id, img1.id],
                                "prompt": "替换主角衣服",
                                "aspect": "16:9",
                                "megapixels": "0.5",
                                "swap_engine": "ref2va",
                                "duration_mode": "preview_5s",
                            },
                        ),
                    ],
                ),
                user.id,
            )
            res = batch_service.submit_batch(db, tela_batch)
            assert res["enqueued"] == 2 and res["invalid"] == 0, res
            for task in db.query(Task).filter_by(batch_id=tela_batch.id).all():
                assert task.status == "PENDING"
                assert task.workflow_version_id is None

            # 2) Submit ComfyUI video-input workflow batch across multiple videos
            mt_type = generation_type_service.get_type_by_code(db, "motion_transfer")
            assert mt_type is not None
            wf = Workflow(
                name=f"mt-wf-{uuid4().hex[:6]}",
                media_type="video",
                generation_type_id=mt_type.id,
                status="active",
            )
            db.add(wf)
            db.flush()
            ver = WorkflowVersion(
                workflow_id=wf.id,
                version=1,
                api_json={
                    "1": {"class_type": "VHS_LoadVideo", "inputs": {"video": "x.mp4"}},
                    "2": {"class_type": "LoadImage", "inputs": {"image": "y.png"}},
                },
                param_schema=[
                    {"key": "source_video", "type": "video", "label": "原始视频", "node": "1", "path": "inputs.video", "required": True},
                    {"key": "target_image", "type": "image", "label": "目标人物图", "node": "2", "path": "inputs.image", "required": True},
                ],
                output_mapping={},
            )
            db.add(ver)
            db.flush()
            wf.current_version_id = ver.id
            db.commit()

            comfy_batch = batch_service.create_batch(
                db,
                BatchCreateIn(
                    name="素材库视频批量工作流",
                    generation_type_id=mt_type.id,
                    workflow_version_id=ver.id,
                    rows=[
                        BatchRowIn(
                            row_no=0,
                            generation_type_id=mt_type.id,
                            workflow_version_id=ver.id,
                            params={"source_video": vid1.id, "target_image": img1.id},
                        ),
                        BatchRowIn(
                            row_no=1,
                            generation_type_id=mt_type.id,
                            workflow_version_id=ver.id,
                            params={"source_video": vid2.id, "target_image": img1.id},
                        ),
                    ],
                ),
                user.id,
            )
            comfy_res = batch_service.submit_batch(db, comfy_batch)
            assert comfy_res["enqueued"] == 2 and comfy_res["invalid"] == 0, comfy_res
    finally:
        if station_id is not None:
            with SessionLocal() as db:
                row = db.get(TelaConnection, station_id)
                if row:
                    db.delete(row)
                    db.commit()
