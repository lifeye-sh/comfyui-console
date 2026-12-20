from __future__ import annotations

import sys

import pytest

from app.short_drama.free_canvas_timeline import (
    _compose_transitions_cmd,
    _overlay_pixel_rect,
    _run_ffmpeg,
    build_ass_subtitles,
    normalize_timeline,
)


def test_normalize_timeline_validates_overlay_clips():
    raw = {
        "schema_version": 1,
        "video_clips": [],
        "audio_tracks": [],
        "subtitle_clips": [],
        "overlay_clips": [
            {
                "id": "ov_st",
                "kind": "sticker",
                "resource_id": 42,
                "start_ms": 200,
                "end_ms": 2500,
                "x": 0.9,
                "y": -0.2,
                "w": 0.25,
                "h": 0.2,
                "opacity": 1.8,
            },
            {
                "id": "ov_st_invalid",
                "kind": "sticker",
                "resource_id": 0,
            },
            {
                "id": "ov_tx",
                "kind": "text",
                "text": "高亮标题\n第二行",
                "start_ms": 500,
                "end_ms": 510,
                "x": 0.2,
                "y": 0.3,
                "w": 0.4,
                "h": 0.15,
                "font_size": 200,
                "color": "#112233",
                "bg_opacity": 0.6,
            },
            {
                "id": "ov_mos",
                "kind": "mosaic",
                "start_ms": 100,
                "end_ms": 1800,
                "x": 0.4,
                "y": 0.4,
                "w": 0.2,
                "h": 0.2,
                "mosaic_mode": "blur",
                "intensity": 100,
            },
        ],
    }

    norm = normalize_timeline(raw)
    overlays = norm["overlay_clips"]
    assert len(overlays) == 3

    st = overlays[0]
    assert st["kind"] == "sticker"
    assert st["resource_id"] == 42
    assert st["x"] == 0.75  # clamped <= 1 - w
    assert st["y"] == 0.0
    assert st["opacity"] == 1.0

    tx = overlays[1]
    assert tx["kind"] == "text"
    assert tx["end_ms"] == 600  # enforced MIN_CLIP_MS = 100
    assert tx["font_size"] == 120
    assert tx["color"] == "#112233"
    assert tx["bg_opacity"] == 0.6

    mos = overlays[2]
    assert mos["kind"] == "mosaic"
    assert mos["mosaic_mode"] == "blur"
    assert mos["intensity"] == 48


def test_overlay_pixel_rect_even_alignment_and_ass_text_overlays():
    rx, ry, rw, rh = _overlay_pixel_rect(
        {"x": 0.5, "y": 0.5, "w": 0.333, "h": 0.251},
        1920,
        1080,
        even=True,
        min_size=8,
    )
    assert rw % 2 == 0 and rh % 2 == 0
    assert 0 <= rx <= 1920 - rw
    assert 0 <= ry <= 1080 - rh

    ass = build_ass_subtitles(
        subtitles=[],
        w=1280,
        h=720,
        text_overlays=[
            {
                "text": "重点画面",
                "start_ms": 0,
                "end_ms": 2000,
                "x": 0.25,
                "y": 0.25,
                "w": 0.5,
                "h": 0.5,
                "font_size": 44,
                "color": "#FFD32A",
                "stroke_color": "#000000",
                "stroke_width": 3,
                "bg_color": "#000000",
                "bg_opacity": 0.0,
                "opacity": 1.0,
            }
        ],
    )
    assert "\\an5\\pos(640,360)" in ass
    assert "重点画面" in ass


def test_compose_transitions_cmd_uses_uniform_timebase():
    placed = [
        {"duration_ms": 3000, "start_ms": 0, "end_ms": 3000, "transition_overlap_ms": 500, "clip": {"transition_out": {"type": "crossfade", "duration_ms": 500}}},
        {"duration_ms": 3000, "start_ms": 2500, "end_ms": 5500, "transition_overlap_ms": 0, "clip": {"transition_out": {"type": "none"}}},
    ]
    cmd, total_ms = _compose_transitions_cmd(["a.mp4", "b.mp4"], placed, "out.mp4", 30, actual_durs_ms=[2900, 3000])
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "settb=1/90000,setpts=PTS-STARTPTS,fps=30" in fc
    assert "offset=2.400" in fc
    assert "90000" in cmd
    assert total_ms >= 5400


def test_run_ffmpeg_aborts_on_stall_timeout(monkeypatch):
    import subprocess as real_subprocess

    real_popen = real_subprocess.Popen

    def fake_popen(full_cmd, **kwargs):
        # Strip ffmpeg-only flags inserted by _run_ffmpeg so python -c runs cleanly
        clean = [full_cmd[0], *full_cmd[6:]]
        return real_popen(clean, **kwargs)

    monkeypatch.setattr("app.short_drama.free_canvas_timeline.subprocess.Popen", fake_popen)
    stall_cmd = [sys.executable, "-c", "import time; time.sleep(5)"]
    with pytest.raises(RuntimeError, match="无输出卡死"):
        _run_ffmpeg(987654, stall_cmd, 1000, lambda _p: None, stall_timeout_sec=0.4)
