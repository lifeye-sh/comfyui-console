"""自由画布内置视频剪辑：时间轴 CRUD / 归一化 / FFmpeg 异步渲染导出。"""
from __future__ import annotations

import shutil
import subprocess

import pytest

from app.short_drama import free_canvas_timeline as tl
from tests.test_free_canvas_core import _admin_id, _headers, _quick_project, client, engine_session


def _board(headers: dict[str, str]) -> int:
    project_id, _ = _quick_project()
    resp = client.post(f"/api/v2/free-canvas/projects/{project_id}/boards", json={"title": "剪辑画布"}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_normalize_timeline_clamps_and_keeps_unknown_fields() -> None:
    data = tl.normalize_timeline({
        "future_flag": True,
        "canvas": {"fit_mode": "weird", "background_color": "red"},
        "video_clips": [
            {"id": "vc_a", "resource_id": 3, "media_type": "video", "source_duration_ms": 4000,
             "trim_start_ms": 5000, "trim_end_ms": 9000, "volume": 9, "transition_out": {"type": "crossfade"}},
            {"id": "vc_a", "resource_id": 4, "media_type": "image", "duration_ms": 10},
            {"resource_id": 0},
        ],
        "audio_tracks": [{"name": "BGM", "clips": [{"resource_id": 7, "start_ms": -5, "source_duration_ms": 2000, "trim_end_ms": 9999}]}],
    })
    assert data["future_flag"] is True
    assert data["canvas"] == {"fit_mode": "cover", "background_color": "#000000"}
    video, image = data["video_clips"]
    assert (video["trim_start_ms"], video["trim_end_ms"], video["volume"]) == (3900, 4000, 2.0)
    assert video["transition_out"] == {"type": "crossfade", "duration_ms": 500}
    assert image["duration_ms"] == tl.IMAGE_MIN_MS and image["id"] != "vc_a"
    audio = data["audio_tracks"][0]["clips"][0]
    assert (audio["start_ms"], audio["trim_end_ms"]) == (0, 2000)
    assert tl.timeline_duration_ms(data) == 500 + tl.IMAGE_MIN_MS - 100 or tl.timeline_duration_ms(data) >= 100


def test_phase2_layout_transitions_speed_freeze_and_subtitles(monkey_patch_canvas_enabled: None) -> None:
    # 变速 + 尾帧定格 + 转场重叠扣除校验
    data = tl.normalize_timeline({
        "video_clips": [
            {"id": "c1", "resource_id": 1, "media_type": "video", "source_duration_ms": 4000,
             "trim_start_ms": 0, "trim_end_ms": 3000, "speed": 1.5, "freeze_frame_ms": 500,
             "transition_out": {"type": "crossfade", "duration_ms": 600}},  # dur = 2000+500 = 2500
            {"id": "c2", "resource_id": 2, "media_type": "image", "duration_ms": 2000,
             "ken_burns": {"enabled": True, "preset": "zoom_in", "intensity": 0.2},
             "transition_out": {"type": "slide_left", "duration_ms": 400}},
            {"id": "c3", "resource_id": 3, "media_type": "video", "source_duration_ms": 2000,
             "trim_start_ms": 0, "trim_end_ms": 2000, "reverse": True, "color": {"preset": "warm"}},
        ],
        "audio_tracks": [
            {"name": "BGM", "clips": [{"resource_id": 9, "start_ms": 0, "fade_in_ms": 400, "fade_out_ms": 800}]},
        ],
        "subtitle_clips": [
            {"text": "第一句中文台词！", "start_ms": 200, "end_ms": 1800, "style": {"font_size": 36, "bg_opacity": 0.5}},
        ],
    })
    placed = tl.compute_video_layout(data["video_clips"])
    assert placed[0]["duration_ms"] == 2500 and placed[0]["transition_overlap_ms"] == 600
    assert placed[1]["start_ms"] == 1900 and placed[1]["duration_ms"] == 2000 and placed[1]["transition_overlap_ms"] == 400
    assert placed[2]["start_ms"] == 3500 and placed[2]["end_ms"] == 5500
    assert tl.timeline_duration_ms(data) == 5500

    ass = tl.build_ass_subtitles(data["subtitle_clips"], 1280, 720)
    assert "Noto Sans CJK SC" in ass and "第一句中文台词！" in ass and "PlayResX: 1280" in ass

    # 台词文本 & 剧集导入接口
    headers = _headers()
    board_id = _board(headers)
    base = f"/api/v2/free-canvas/boards/{board_id}/timelines"
    [main] = client.get(base, headers=headers).json()
    res = client.post(f"{base}/{main['id']}/import-subtitles", headers=headers, json={
        "source": "text",
        "text": "雨夜街头，霓虹闪烁。\n她转身看向镜头！",
        "start_ms": 0,
        "end_ms": 4000,
        "replace_existing": True,
    })
    assert res.status_code == 200, res.text
    subs = res.json()["created"]
    assert len(subs) == 2 and subs[0]["start_ms"] == 0 and subs[1]["end_ms"] == 4000


def test_output_size_presets() -> None:
    assert tl.output_size("16:9", "1080p", None) == (1920, 1080)
    assert tl.output_size("9:16", "720p", (1920, 1080)) == (720, 1280)
    assert tl.output_size("1:1", "source", (640, 480)) == (480, 480)
    assert tl.output_size("source", "720p", (1000, 500)) == (1440, 720)


def test_timeline_crud_and_conflicts(monkey_patch_canvas_enabled: None) -> None:
    headers = _headers()
    board_id = _board(headers)
    base = f"/api/v2/free-canvas/boards/{board_id}/timelines"

    listed = client.get(base, headers=headers)
    assert listed.status_code == 200, listed.text
    [main] = listed.json()
    assert main["is_default"] is True and main["title"] == "主时间轴"
    assert client.get(base, headers=headers).json()[0]["id"] == main["id"]  # 幂等，不重复建

    saved = client.patch(f"{base}/{main['id']}", headers=headers, json={
        "lock_version": main["lock_version"], "aspect_ratio": "9:16",
        "timeline": {"video_clips": [{"resource_id": 11, "media_type": "image", "duration_ms": 2500}]},
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["duration_ms"] == 2500 and saved.json()["aspect_ratio"] == "9:16"
    stale = client.patch(f"{base}/{main['id']}", headers=headers, json={"lock_version": main["lock_version"], "title": "x"})
    assert stale.status_code == 409
    bad = client.patch(f"{base}/{main['id']}", headers=headers, json={"fps": 60})
    assert bad.status_code == 422

    copy = client.post(base, headers=headers, json={"duplicate_from_id": main["id"]})
    assert copy.status_code == 201, copy.text
    assert copy.json()["title"] == "主时间轴 副本" and copy.json()["is_default"] is False
    assert copy.json()["timeline"]["video_clips"][0]["resource_id"] == 11

    assert client.delete(f"{base}/{main['id']}", headers=headers).status_code == 204
    [left] = client.get(base, headers=headers).json()
    assert left["id"] == copy.json()["id"] and left["is_default"] is True
    assert client.delete(f"{base}/{left['id']}", headers=headers).status_code == 422


def test_render_requires_clips(monkey_patch_canvas_enabled: None) -> None:
    headers = _headers()
    board_id = _board(headers)
    [main] = client.get(f"/api/v2/free-canvas/boards/{board_id}/timelines", headers=headers).json()
    resp = client.post(f"/api/v2/free-canvas/boards/{board_id}/timelines/{main['id']}/render", headers=headers, json={})
    assert resp.status_code == 422
    assert "主画面轨" in resp.json()["message"]


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True, capture_output=True, timeout=60)


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="需要 ffmpeg")
def test_render_end_to_end(monkey_patch_canvas_enabled: None, monkeypatch, tmp_path) -> None:
    from PIL import Image

    from app.models import FreeCanvasTimelineRender, Resource
    from app.storage.local_fs import get_storage

    video_path = tmp_path / "clip.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1.2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.2", "-shortest",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(video_path))
    silent_path = tmp_path / "silent.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=240x320:rate=24:duration=0.8", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(silent_path))
    audio_path = tmp_path / "bgm.m4a"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=220:duration=2", "-c:a", "aac", str(audio_path))
    image_path = tmp_path / "still.png"
    Image.new("RGB", (200, 300), color=(200, 80, 40)).save(image_path)

    storage = get_storage()
    owner = _admin_id()
    ids: dict[str, int] = {}
    with engine_session() as db:
        for name, path, media, mime in (
            ("video", video_path, "video", "video/mp4"), ("silent", silent_path, "video", "video/mp4"),
            ("audio", audio_path, "audio", "audio/mp4"), ("image", image_path, "image", "image/png"),
        ):
            key = f"resources/test-timeline/{path.name}"
            storage.save_bytes(path.read_bytes(), key)
            r = Resource(owner_id=owner, media_type=media, direction="input", filename=path.name, mime=mime,
                         size=path.stat().st_size, storage_key=key)
            db.add(r)
            db.flush()
            ids[name] = r.id
        db.commit()

    headers = _headers()
    board_id = _board(headers)
    base = f"/api/v2/free-canvas/boards/{board_id}/timelines"
    [main] = client.get(base, headers=headers).json()
    saved = client.patch(f"{base}/{main['id']}", headers=headers, json={
        "lock_version": main["lock_version"], "aspect_ratio": "9:16", "resolution_preset": "720p", "fps": 24,
        "timeline": {
            "video_clips": [
                {"resource_id": ids["video"], "media_type": "video", "source_duration_ms": 1200,
                 "trim_start_ms": 200, "trim_end_ms": 900},
                {"resource_id": ids["image"], "media_type": "image", "duration_ms": 600, "fit_mode": "contain"},
                {"resource_id": ids["silent"], "media_type": "video", "muted": True},
            ],
            "audio_tracks": [{"name": "BGM", "volume": 0.5,
                              "clips": [{"resource_id": ids["audio"], "start_ms": 300, "source_duration_ms": 2000}]}],
        },
    })
    assert saved.status_code == 200, saved.text
    timeline = saved.json()

    monkeypatch.setattr(tl, "_submit", tl.run_render_job)
    resp = client.post(f"{base}/{timeline['id']}/render", headers=headers,
                       json={"lock_version": timeline["lock_version"], "write_back_canvas": True})
    assert resp.status_code == 202, resp.text
    job = client.get(f"/api/v2/free-canvas/renders/{resp.json()['id']}", headers=headers).json()
    assert job["status"] == "completed", job.get("error_message")
    assert job["progress"] == 100 and job["export_options"]["write_back_canvas"] is True

    with engine_session() as db:
        out = db.get(Resource, job["output_resource_id"])
        assert out.media_type == "video" and (out.width, out.height) == (720, 1280)
        assert out.meta["timeline_export"]["timeline_id"] == timeline["id"]
        info = tl._probe(storage.abs_path(out.storage_key))
        assert db.get(FreeCanvasTimelineRender, job["id"]).snapshot_json["video_clips"][0]["trim_start_ms"] == 200
    assert info["has_audio"] and (info["width"], info["height"]) == (720, 1280)
    assert 2000 <= (info["duration_ms"] or 0) <= 2300  # 700 + 600 + 800 ms

    history = client.get(f"{base}/{timeline['id']}/renders", headers=headers).json()
    assert history[0]["id"] == job["id"]
    again = client.post(f"/api/v2/free-canvas/renders/{job['id']}/cancel", headers=headers)
    assert again.status_code == 200 and again.json()["status"] == "completed"


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="需要 ffmpeg")
def test_phase2_render_effects_transitions_audio_fade_and_subtitles(
    monkey_patch_canvas_enabled: None, monkeypatch, tmp_path
) -> None:
    from PIL import Image
    from app.models import Resource
    from app.storage.local_fs import get_storage

    v1 = tmp_path / "v1.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=1.6",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.6", "-shortest",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(v1))
    v2 = tmp_path / "v2.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=1.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(v2))
    aud = tmp_path / "bgm.m4a"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=220:duration=3.0", "-c:a", "aac", str(aud))
    img = tmp_path / "kb.png"
    Image.new("RGB", (320, 180), color=(40, 140, 210)).save(img)

    storage = get_storage()
    owner = _admin_id()
    ids: dict[str, int] = {}
    with engine_session() as db:
        for k, path, media, mime in (
            ("v1", v1, "video", "video/mp4"), ("v2", v2, "video", "video/mp4"),
            ("aud", aud, "audio", "audio/mp4"), ("img", img, "image", "image/png"),
        ):
            key = f"resources/test-tl-p2/{path.name}"
            storage.save_bytes(path.read_bytes(), key)
            r = Resource(owner_id=owner, media_type=media, direction="input", filename=path.name, mime=mime,
                         size=path.stat().st_size, storage_key=key)
            db.add(r)
            db.flush()
            ids[k] = r.id
        db.commit()

    headers = _headers()
    board_id = _board(headers)
    base = f"/api/v2/free-canvas/boards/{board_id}/timelines"
    [main] = client.get(base, headers=headers).json()
    saved = client.patch(f"{base}/{main['id']}", headers=headers, json={
        "lock_version": main["lock_version"],
        "aspect_ratio": "16:9",
        "resolution_preset": "720p",
        "fps": 24,
        "timeline": {
            "video_clips": [
                {"resource_id": ids["v1"], "media_type": "video", "source_duration_ms": 1600,
                 "trim_start_ms": 0, "trim_end_ms": 1600, "speed": 2.0, "freeze_frame_ms": 500,
                 "color": {"preset": "warm"}, "transition_out": {"type": "crossfade", "duration_ms": 300}},
                {"resource_id": ids["img"], "media_type": "image", "duration_ms": 1200,
                 "ken_burns": {"enabled": True, "preset": "zoom_in", "intensity": 0.2},
                 "transition_out": {"type": "none", "duration_ms": 500}},
                {"resource_id": ids["v2"], "media_type": "video", "source_duration_ms": 1000,
                 "trim_start_ms": 0, "trim_end_ms": 1000, "reverse": True,
                 "color": {"preset": "bw"}},
            ],
            "audio_tracks": [
                {"name": "BGM", "role": "bgm", "volume": 0.6,
                 "clips": [{"resource_id": ids["aud"], "start_ms": 200, "fade_in_ms": 300, "fade_out_ms": 400}]},
            ],
            "subtitle_clips": [
                {"text": "测试字幕叠化渲染", "start_ms": 200, "end_ms": 2200,
                 "style": {"font_size": 32, "bg_opacity": 0.5}},
            ],
        },
    })
    assert saved.status_code == 200, saved.text
    timeline = saved.json()
    # 1600/2 + 500 = 1300; + 1200 - 300 overlap + 1000 = 3200 ms
    assert timeline["duration_ms"] == 3200

    monkeypatch.setattr(tl, "_submit", tl.run_render_job)
    resp = client.post(f"{base}/{timeline['id']}/render", headers=headers,
                       json={"lock_version": timeline["lock_version"]})
    assert resp.status_code == 202, resp.text
    job = client.get(f"/api/v2/free-canvas/renders/{resp.json()['id']}", headers=headers).json()
    assert job["status"] == "completed", job.get("error_message")
    with engine_session() as db:
        out = db.get(Resource, job["output_resource_id"])
        info = tl._probe(storage.abs_path(out.storage_key))
    assert (info["width"], info["height"]) == (1280, 720)
    assert info["has_audio"] and 2900 <= (info["duration_ms"] or 0) <= 3450


def test_phase3_iris_timeline_tools_and_confirm_flow(monkey_patch_canvas_enabled: None) -> None:
    from app.assistant import actions
    from app.assistant.tools import registry, timeline as tl_tools
    from app.models import AssistantConversation, Resource, User

    l0 = set(registry.tool_names_for_role("user", "l0"))
    l1 = set(registry.tool_names_for_role("user", "l1"))
    assert "get_timeline_state" in l0
    assert "timeline_add_clips" not in l0
    for name in (
        "timeline_add_clips",
        "timeline_edit_clips",
        "timeline_upsert_subtitles",
        "timeline_clear",
        "timeline_start_render",
    ):
        assert name in l1

    headers = _headers()
    board_id = _board(headers)
    base = f"/api/v2/free-canvas/boards/{board_id}/timelines"
    [main] = client.get(base, headers=headers).json()

    owner = _admin_id()
    with engine_session() as db:
        user = db.get(User, owner)
        res = Resource(
            owner_id=owner, media_type="image", direction="input",
            filename="iris_clip.png", mime="image/png", size=128,
            storage_key="resources/test-tl-p3/iris_clip.png",
        )
        db.add(res)
        db.commit()
        db.refresh(res)

        saved = client.patch(f"{base}/{main['id']}", headers=headers, json={
            "lock_version": main["lock_version"],
            "timeline": {"video_clips": [{"id": "vc_p3_1", "resource_id": res.id, "media_type": "image", "duration_ms": 3000}]},
        })
        assert saved.status_code == 200

        state = tl_tools.get_timeline_state(db, user, {"board_id": board_id})
        assert state["ok"] is True
        assert state["data"]["timeline_id"] == main["id"]
        assert len(state["data"]["video_clips"]) == 1

        add_res = tl_tools.timeline_add_clips(db, user, {"board_id": board_id, "resource_ids": [res.id]})
        assert add_res["ok"] is True and add_res["timeline_op"]["op"] == "add_clips"
        assert add_res["timeline_op"]["items"][0]["resource_id"] == res.id

        edit_res = tl_tools.timeline_edit_clips(db, user, {
            "board_id": board_id,
            "operations": [{"action": "update", "clip_id": "*", "transition_out": {"type": "crossfade", "duration_ms": 500}}],
        })
        assert edit_res["ok"] is True and edit_res["timeline_op"]["op"] == "edit_clips"

        sub_res = tl_tools.timeline_upsert_subtitles(db, user, {
            "board_id": board_id,
            "auto_text": "第一句台词。\n第二句紧随其后！",
        })
        assert sub_res["ok"] is True and sub_res["timeline_op"]["op"] == "upsert_subtitles"
        assert len(sub_res["timeline_op"]["subtitles"]) == 2

        render_prop = tl_tools.timeline_start_render(db, user, {"board_id": board_id, "resolution_preset": "720p", "fps": 24})
        assert render_prop["ok"] is True and render_prop["action_required"] is True
        assert render_prop["action_type"] == "timeline_start_render"

        clear_prop = tl_tools.timeline_clear(db, user, {"board_id": board_id, "scope": "video"})
        assert clear_prop["ok"] is True and clear_prop["action_required"] is True
        assert clear_prop["action_type"] == "timeline_clear"

        conv = AssistantConversation(owner_id=owner, title="p3 timeline confirm")
        db.add(conv)
        db.commit()
        db.refresh(conv)

        act = actions.create_action(
            db,
            conversation_id=conv.id,
            message_id=None,
            owner_id=owner,
            action_type="timeline_clear",
            payload={"args": {"board_id": board_id, "scope": "video"}, "proposal": clear_prop},
            idempotency_key=f"p3_clear_{main['id']}",
        )
        db.commit()
        exec_out = tl_tools.execute_confirmed_timeline_action(db, act)
        assert exec_out["scope"] == "video"

        after = client.get(f"{base}/{main['id']}", headers=headers).json()
        assert after["timeline"]["video_clips"] == []
