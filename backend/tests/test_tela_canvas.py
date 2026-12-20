import asyncio
import pytest
from app.queue.dispatcher import Dispatcher
from app.queue.tela import execute
from app.services.tela_service import Studio
from app.short_drama.ai_service import encrypt_api_key
from app.db import SessionLocal
from app.models import FreeCanvasNode, FreeCanvasEdge, Resource, Task, TaskResource, User
from app.models.ai import TelaConnection
from app.short_drama import free_canvas_service as canvas, free_canvas_run as runner
from app.storage.local_fs import get_storage
from uuid import uuid4

def create_demo(db, station_id, owner, picture):
    project = canvas.ensure_project(db, owner)
    board = canvas.create_board(db, owner, project.id, title="Tela · 图生视频验证", episode_id=None, viewport=None)
    key = "resources/tela-check/" + uuid4().hex + ".png"
    get_storage().save_bytes(picture, key)
    resource = Resource(owner_id=owner, storage_key=key, filename="tela-check.png", size=len(picture),
                        media_type="image", mime="image/png", direction="input")
    db.add(resource)
    db.flush()
    source = FreeCanvasNode(board_id=board.id, kind="content", pos_x=70, pos_y=140,
                            payload={"resource_id":resource.id,"media_type":"image","source":"uploads"})
    video = FreeCanvasNode(board_id=board.id, kind="generator", pos_x=460, pos_y=80,
                           payload={"execution_provider":"tela", "tela":{"station":station_id,"seconds":5},
                                    "prompt":"A slow camera push toward a stylized mountain lake at sunset. Gentle ripples move across the water, clouds drift slowly to the right. Keep the composition steady."})
    db.add_all([source,video])
    db.flush()
    db.add(FreeCanvasEdge(board_id=board.id, from_node_id=source.id, to_node_id=video.id, to_port="in"))
    db.commit()
    bid, nid = board.id, video.id
    db.expire_all()
    result = runner.run_nodes(db, owner, bid, [nid])
    assert result["submitted"] == 1, result
    db.commit()
    return bid, db.query(Task).filter_by(batch_id=result["batch_id"]).one().id


def test_tela_canvas(monkeypatch):
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        station = TelaConnection(name="test-local", endpoint="http://test-studio/mcp",
                                 token_encrypted=encrypt_api_key("mock"))
        db.add(station)
        db.commit()
        board_id, task_id = create_demo(db, station.id, user.id, b"test image")
    calls = []

    def rpc(self, method, **params):
        if method == "tools/list":
            return {"get_capabilities","get_task_status","submit_video","upload_media","cancel_task"}
        args = params["arguments"]
        name = params["name"]
        calls.append(name)
        if name == "get_capabilities":
            return {"ready_for_video": True, "checkpoints": ["hybrid_fl2va_ref2va", "h3_fl2va_int8"]}
        if name == "upload_media":
            return {"media_id":"upload:a.png"}
        if name == "submit_video":
            assert args["checkpoint"] == "h3_fl2va_int8"
            assert args["single_media_id"] == "upload:a.png" and args["seconds"] == 5
            return {"task_ids":["remote-1"]}
        assert args["task_id"] == "remote-1"
        return {"status":"done","artifact_path":"/artifacts/video/a.mp4"}

    monkeypatch.setattr(Studio, "request", rpc)
    monkeypatch.setattr(Studio, "download", lambda self, path: b"mock mp4")
    dispatcher = Dispatcher()
    monkeypatch.setattr(dispatcher, "_publish", lambda *args, **kwargs: asyncio.sleep(0))
    asyncio.run(execute(dispatcher, task_id))
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "SUCCESS", task.error
        assert task.prompt_id == "remote-1" and not task.workflow_version_id
        assert calls.count("submit_video") == 1
        assert runner.apply_completed_outputs(db, task)
        db.commit()
        assert db.query(TaskResource).filter_by(task_id=task_id,role="output").count() == 1
        assert db.query(FreeCanvasNode).filter_by(board_id=board_id).count() == 3


def test_checkpoint_selection():
    from app.services.tela_service import select_checkpoint
    models = ["minimax_h3_hybrid_fl2va_ref2va.safetensors", "minimax_h3_fl2va.safetensors"]
    assert select_checkpoint("auto", models) == models[1]
    assert select_checkpoint(models[0], models) == models[0]
    assert select_checkpoint("auto", []) == "auto"


def test_resume_existing_job_without_submission(monkeypatch):
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        station = TelaConnection(name="test-resume", endpoint="http://resume/mcp",
                                 token_encrypted=encrypt_api_key("mock"))
        db.add(station)
        db.commit()
        _, task_id = create_demo(db, station.id, user.id, b"test image")
        task = db.get(Task, task_id)
        task.prompt_id, task.status = "resume-1", "RUNNING"
        db.commit()
    calls = []

    def call(self, name, **kwargs):
        calls.append(name)
        assert kwargs == {"task_id": "resume-1"}
        return {"status": "done", "artifact_path": "/artifacts/video/a.mp4"}

    monkeypatch.setattr(Studio, "call", call)
    monkeypatch.setattr(Studio, "download", lambda self, path: b"mock mp4")
    dispatcher = Dispatcher()
    monkeypatch.setattr(dispatcher, "_publish", lambda *args, **kwargs: asyncio.sleep(0))
    asyncio.run(execute(dispatcher, task_id))
    asyncio.run(execute(dispatcher, task_id))
    assert calls == ["get_task_status"]
    with SessionLocal() as db:
        assert db.get(Task, task_id).status == "SUCCESS"
        assert db.query(TaskResource).filter_by(task_id=task_id, role="output").count() == 1


@pytest.mark.parametrize("mode,types,expected", [
    ("t2i", [], {"submode":"standard","ref_media_ids":[]}),
    ("ref_image", ["image","image"], {"submode":"standard","ref_media_ids":["upload:0.png","upload:1.png"]}),
    ("image_inpaint", ["image","image"], {"submode":"inpaint","canvas_media_id":"upload:1.png","mask_media_id":"upload:0.png"}),
    ("video_inpaint", ["video","image"], {"submode":"inpaint","canvas_media_id":"upload:0.mp4","mask_media_id":"upload:1.png"}),
    ("person_replace", ["image","video","image"], {"video_media_id":"upload:1.mp4","role_media_id":"upload:0.png","extra_media_ids":["upload:2.png"]}),
    ("viggle_edit", ["image","video"], {"video_media_id":"upload:1.mp4","role_media_id":"upload:0.png","extra_media_ids":[]}),
    ("last_frame", ["image"], {"submode":"fl2va","last_media_id":"upload:0.png"}),
    ("t2v", [], {"submode": "single"}),
    ("start_end", ["image", "image"], {"submode": "fl2va", "first_media_id": "upload:1.png", "last_media_id": "upload:0.png"}),
    ("multiref", ["video", "image", "audio", "image"], {
        "submode": "multiref", "ref_media_ids": ["upload:1.png", "upload:3.png", "upload:0.mp4", "upload:2.wav"]}),
])
def test_tela_modes(monkeypatch, mode, types, expected):
    import base64
    from app.models import GenerationType
    suffix = {"image": ".png", "video": ".mp4", "audio": ".wav"}
    with SessionLocal() as db:
        owner = db.query(User).filter_by(role="admin").first().id
        station = TelaConnection(name=mode, endpoint=f"http://{mode}/mcp", token_encrypted=encrypt_api_key("mock"))
        db.add(station)
        board = canvas.create_board(db, owner, canvas.ensure_project(db, owner).id,
                                    title=mode, episode_id=None, viewport=None)
        target = FreeCanvasNode(board_id=board.id, kind="generator", payload={
            "execution_provider": "tela", "prompt": "slow pan || push forward" if mode == "t2v" else "slow pan",
            "tela": {"mode":mode, "reverse":mode != "video_inpaint", "station":station.id}})
        db.add(target)
        db.flush()
        for i, media_type in enumerate(types):
            key = f"tests/{mode}/{i}{suffix[media_type]}"
            get_storage().save_bytes(str(i).encode(), key)
            item = Resource(owner_id=owner, filename=key, storage_key=key, media_type=media_type, size=1)
            db.add(item)
            db.flush()
            node = FreeCanvasNode(board_id=board.id, kind="content", payload={"resource_id":item.id})
            db.add(node)
            db.flush()
            db.add(FreeCanvasEdge(board_id=board.id, from_node_id=node.id, to_node_id=target.id, to_port="in"))
            db.flush()
        db.commit()
        result = runner.run_nodes(db, owner, board.id, [target.id])
        task_id = result["results"][0]["task_id"]
        task = db.get(Task, task_id)
        assert db.get(GenerationType, task.generation_type_id).code == mode
    submitted = []
    kind = ("image" if mode in ("t2i", "ref_image", "image_inpaint") else
            "swap" if mode in ("person_replace", "viggle_edit") else "video")
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", (96, 96)).save(buf, "PNG")

    def rpc(self, name, **args):
        if name == "upload_media":
            idx = base64.b64decode(args["content_base64"]).decode()
            return {"media_id": "upload:" + idx + suffix[types[int(idx)]]}
        if name == "submit_" + kind:
            submitted.append(args)
            return {"task_ids":["test"]}
        return {"status":"done", "artifact_path":f"/artifacts/{kind}/test." + ("png" if kind=="image" else "mp4")}

    monkeypatch.setattr(Studio, "call", rpc)
    monkeypatch.setattr(Studio, "discover", lambda self: {
        "ready":True, "image":True, "ref2va":True, "viggle_edit":True,
        "models":["h3_fl2va","h3_ref2va","h3_image"], "has_ref2va_lora":True})
    monkeypatch.setattr(Studio, "download", lambda *args: buf.getvalue() if kind=="image" else b"video")
    dispatcher = Dispatcher()
    monkeypatch.setattr(dispatcher, "_publish", lambda *args, **kwargs: asyncio.sleep(0))
    asyncio.run(execute(dispatcher, task_id))
    assert len(submitted) == 1
    if mode == "t2v":
        assert submitted[0]["prompt"] == "slow pan || push forward"
        assert "windows" not in submitted[0]
    assert {k:v for k,v in submitted[0].items() if k=="submode" or "media_id" in k} == expected
    if kind == "image":
        assert submitted[0]["checkpoint"] == ("h3_ref2va" if mode == "image_inpaint" else "h3_image") and "seconds" not in submitted[0]
        assert submitted[0]["megapixels"] == "4mp"
    elif kind == "swap":
        assert submitted[0]["custom_prompt"] == "slow pan" and "checkpoint" not in submitted[0]
        assert submitted[0]["swap_engine"] == ("ref2va" if mode == "person_replace" else "viggle_edit")
    else:
        assert submitted[0]["checkpoint"] == ("h3_ref2va" if mode=="multiref" else "h3_fl2va")
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "SUCCESS"
        if mode in ("multiref", "image_inpaint"):
            assert submitted[0]["lora"] == task.params["lora"] == "pika_h3_flex_ref2va_v1_bf16.safetensors"
            assert submitted[0]["lora_strength"] == task.params["lora_strength"] == 1.0
        else:
            assert "lora" not in submitted[0] and "lora_strength" not in submitted[0]
        assert db.query(TaskResource).filter_by(task_id=task_id,role="input").count() == len(types)
        out = db.query(TaskResource).filter_by(task_id=task_id, role="output").one()
        assert db.get(Resource, out.resource_id).media_type == ("image" if kind == "image" else "video")
        assert runner.apply_completed_outputs(db, task)


def test_missing_ref2va_lora(monkeypatch):
    from app.services.tela_service import TelaError
    monkeypatch.setattr(Studio, "discover", lambda self: {"ready": True, "models": ["h3_ref2va"]})
    with pytest.raises(TelaError, match="pika_h3_flex_ref2va_v1_bf16"):
        Studio.choose_model(object.__new__(Studio), "auto", "multiref")


def test_invalid_media_limits():
    from app.services.tela_service import check_inputs, TelaError
    for mode, kinds in [("t2v", ["image"]), ("start_end", ["image","video"]),
                        ("multiref", []), ("multiref", ["audio"]*2),
                        ("multiref", ["image"]*10), ("multiref", ["video"]*17)]:
        with pytest.raises(TelaError):
            check_inputs(mode,kinds)


def test_adapter_selection(monkeypatch):
    from app.services.tela_service import generation_params, TelaError
    studio = object.__new__(Studio)
    monkeypatch.setattr(Studio, "discover", lambda self: {
        "models": ["h3_ref2va"], "ready": True, "loras": ["style.safetensors"]})
    params = generation_params(dict(prompt="sky", mode="multiref", lora="style.safetensors", lora_strength=.55))
    params.update(studio.choose_model("auto", "multiref", params["lora"]))
    assert params["lora"] == "style.safetensors" and params["lora_strength"] == .55
    assert studio.choose_model("auto", "multiref", "none") == {"checkpoint":"h3_ref2va"}
    with pytest.raises(TelaError):
        studio.choose_model("auto", "multiref", "missing.safetensors")
    with pytest.raises(TelaError):
        generation_params(dict(prompt="sky", lora="../style.safetensors"))


def test_candidates():
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        station = TelaConnection(name=uuid4().hex, endpoint="http://candidates/mcp",
                                 token_encrypted=encrypt_api_key("mock"))
        db.add(station)
        db.commit()
        bid, _ = create_demo(db, station.id, user.id, b"test image")
        node = db.query(FreeCanvasNode).filter_by(board_id=bid, kind="generator").one()
        node.payload = {**node.payload, "tela": {"station":station.id,"candidates":3,"seed":2147483647}}
        db.commit()
        result = runner.run_nodes(db, user.id, bid, [node.id])
        assert result["submitted"] == 3, result
        tasks = db.query(Task).filter_by(batch_id=result["batch_id"]).order_by(Task.row_no).all()
        assert [t.params["seed"] for t in tasks] == [2147483647,0,1]
        assert node.payload["run"]["candidate_task_ids"] == [t.id for t in tasks]
        node.payload = {**node.payload, "take_locked": True, "selected_take": 123}
        db.commit()
        with pytest.raises(runner.ValidationError, match="选片已锁定"):
            runner.run_nodes(db, user.id, bid, [node.id])


def test_tracked_mask_video(tmp_path):
    import subprocess
    from PIL import Image, ImageDraw
    from app.services.mask_tracker import render
    for i in range(12):
        image = Image.new("L", (160, 96))
        ImageDraw.Draw(image).rectangle((20 + i*3, 30, 40 + i*3, 50), fill=255)
        image.save(tmp_path / f"{i:02d}.png")
    video = tmp_path / "source.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-framerate", "12", "-i", str(tmp_path / "%02d.png"),
                    "-pix_fmt", "yuv420p", str(video)], check=True)
    data, w, h, duration = render(video, tmp_path / "06.png", .5)
    assert (w, h, duration) == (160, 96, 1)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                         input=data, capture_output=True, check=True).stdout
    assert len(raw) == 12*w*h
    for i in range(12):
        frame = Image.frombytes("L", (w,h), raw[i*w*h:(i+1)*w*h])
        assert abs(frame.point(lambda v: 255 if v > 128 else 0).getbbox()[0] - (20+i*3)) <= 1


def test_canvas_image_provider():
    from app.services.image_provider_service import save, ImageProviderInput
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        config = save(db, user.id, ImageProviderInput(
            name="canvas-test", provider="gemini_web2api", base_url="https://example.invalid/v1",
            model="gemini-image", api_key="mock", enabled=True, timeout_seconds=30))
        project = canvas.ensure_project(db, user.id)
        board = canvas.create_board(db, user.id, project.id, title="api", episode_id=None, viewport=None)
        node = FreeCanvasNode(board_id=board.id, kind="generator", pos_x=0, pos_y=0,
            payload={"execution_provider":"gemini_image", "gemini":{"provider_id":config.id}, "prompt":"sky"})
        db.add(node)
        db.commit()
        result = runner.run_nodes(db, user.id, board.id, [node.id])
        task = db.query(Task).filter_by(batch_id=result["batch_id"]).one()
        assert task.status == "PENDING" and task.params["__provider_config_id"] == config.id
        assert task.params["__canvas_ref"]["node_id"] == node.id
        task.status = "CANCELLED"
        db.commit()


@pytest.mark.parametrize("mode,expected", [
    ("t2v","T2VA"), ("i2v","I2VA"), ("start_end","FL2VA"), ("last_frame","L2VA"),
    ("multiref","Ref2VA"), ("image_inpaint","遮罩外"), ("gemini_image","静态画面"),
    ("workflow","运镜"), ("person_replace","替换目标"), ("video_inpaint","局部重绘"),
])
def test_writer_rules(mode, expected):
    from app.api.v2.tela import PromptDraft, prompt_rules
    rules, sections = prompt_rules(PromptDraft(provider_id=1, draft="雨夜", mode=mode))
    assert expected in rules
    if mode == "multiref":
        assert len(sections) == 6
    if mode == "t2v":
        assert sections[0] == "integrated_multimodal_description"


@pytest.mark.parametrize("seconds,draft,manual,count", [
    (5, "sunrise", 0, 1), (8, "walk || turn", 0, 2),
    (12, "第 一 窗 走路 第二窗 回头", 0, 2),
    (16, "[Shot 1] walk [Shot 2] turn", 0, 2),
    (22, "sunrise", 0, 1), (23, "sunrise", 0, 3), (24, "sunrise", 0, 4),
    (30, "sunrise", 0, 4), (24, "walk || turn", 1, 1),
    (12, "walk", 3, 3),
])
def test_window_planning(seconds, draft, manual, count):
    from app.api.v2.tela import PromptDraft, prompt_rules, requested_windows
    body = PromptDraft(provider_id=1, mode="i2v", seconds=seconds, draft=draft, windows=manual)
    assert requested_windows(body) == count
    rules, _ = prompt_rules(body)
    assert ("恰好" in rules) == (count > 1)
    assert "首镜不标时间" in rules


def test_window_validation():
    from fastapi import HTTPException
    from app.api.v2.tela import PromptDraft, prompt_warning, requested_windows, window_plan
    for seconds in range(1,31):
        plan = window_plan(seconds)
        assert plan["recommended"] in plan["counts"]
    for mode, videos, seconds in [("t2v",0,2), ("multiref",2,12), ("video_inpaint",0,12)]:
        body = PromptDraft(provider_id=1, mode=mode, videos=videos, seconds=seconds, windows=2)
        with pytest.raises(HTTPException):
            requested_windows(body)
    fields = ("integrated_multimodal_description", "overall_soundscape", "non_diegetic_music")
    part = "integrated_multimodal_description [Shot 1] walk overall_soundscape steps non_diegetic_music N/A"
    assert not prompt_warning(part + " || " + part, fields, 2, 12)
    assert "第 2 段" in prompt_warning(part + " || short", fields, 2, 12)
    assert "时间戳" in prompt_warning(part + " [Shot 2] At 00:07.000", fields, 1, 6)
    assert "需要 2 段" in prompt_warning(part, fields, 2, 12)


def test_prompt_writer(monkeypatch):
    from fastapi import HTTPException
    from app.api.v2 import tela
    from app.short_drama import ai_service
    from types import SimpleNamespace
    import httpx

    config = SimpleNamespace(api_key_encrypted=encrypt_api_key("mock"), model="vision",
                             base_url="https://example.invalid/v1", max_tokens=3000, timeout_seconds=30)
    monkeypatch.setattr(ai_service, "provider", lambda *a: config)
    monkeypatch.setattr(tela, "sample_frames", lambda r: [str(r.id)])
    calls = []
    def post(url, **kwargs):
        calls.append(kwargs["json"]["messages"])
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices":[{"message":{"content":"test output"}}]})
    monkeypatch.setattr(tela.httpx, "post", post)
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        body = tela.PromptDraft(provider_id=1, mode="start_end", seconds=8)
        with pytest.raises(HTTPException) as exc:
            tela.write_prompt(body, user, db)
        assert exc.value.status_code == 422 and not calls
        images = [Resource(owner_id=user.id, storage_key=uuid4().hex, filename="scene.png",
                           size=1, media_type="image", mime="image/png", direction="input") for _ in range(2)]
        db.add_all(images)
        db.flush()
        body.image_ids = [i.id for i in reversed(images)]
        with pytest.raises(HTTPException) as exc:
            tela.write_prompt(body, SimpleNamespace(id=-1), db)
        assert exc.value.status_code == 404 and not calls
        response = tela.write_prompt(body, user, db)
        assert response["warning"] and response["prompt"] == "test output"
        assert "8 秒" in calls[0][0]["content"]
        parts = calls[0][1]["content"]
        assert "首帧" in parts[1]["text"] and "尾帧" in parts[3]["text"]
        assert parts[2]["image_url"]["url"] == str(images[1].id)
        body = tela.PromptDraft(provider_id=1, mode="t2i", draft="雨夜")
        assert not tela.write_prompt(body, user, db)["warning"]
        assert calls[1][1]["content"] == "雨夜"
        body = tela.PromptDraft(provider_id=1, mode="t2v", draft="雨夜 || 天晴", seconds=8)
        response = tela.write_prompt(body, user, db)
        assert response["windows"] == 2 and "需要 2 段" in response["warning"]
        assert "恰好 2" in calls[2][0]["content"]


def test_vision(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.api.v2 import tela
    from app.short_drama import ai_service
    import httpx

    config = SimpleNamespace(api_key_encrypted=encrypt_api_key("mock"), model="vision",
                             base_url="https://example.invalid/v1", max_tokens=512, timeout_seconds=30)
    monkeypatch.setattr(ai_service, "provider", lambda *a: config)
    monkeypatch.setattr(tela, "sample_frames", lambda r: ["frame1","frame2"])
    def post(url, **kwargs):
        assert len(kwargs["json"]["messages"][1]["content"]) == 2
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices":[{"message":{"content":"sunset"}}]})
    monkeypatch.setattr(tela.httpx, "post", post)
    with SessionLocal() as db:
        user = db.query(User).filter_by(role="admin").first()
        resource = Resource(owner_id=user.id, storage_key=uuid4().hex, filename="scene.png",
                            size=1, media_type="image", mime="image/png", direction="input")
        db.add(resource)
        db.flush()
        body = tela.DescribeInput(resource_id=resource.id, provider_id=1)
        with pytest.raises(HTTPException) as exc:
            tela.describe_media(body, SimpleNamespace(id=-1), db)
        assert exc.value.status_code == 404
        assert tela.describe_media(body, user, db) == {"prompt":"sunset","frames":2}


def test_studio_progress():
    from app.queue.tela import rendering_progress
    assert rendering_progress("[Tela] step 20/25 102.3 s / ~131 s", "RUNNING") == 80
    assert rendering_progress("step 25/25", "RUNNING") == 99
    assert rendering_progress("step 1/0", "RUNNING") == 5
    assert rendering_progress("rendering 45.5%", "RUNNING") == 45
    assert rendering_progress("", "QUEUED") == 2
