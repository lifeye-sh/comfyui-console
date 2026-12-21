"""Tela Studio MCP transport and media generation adapters."""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Literal
from urllib.parse import quote, unquote

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.models import Resource, GenerationType
from app.models.ai import TelaConnection
from app.short_drama.ai_service import decrypt_api_key, AIConfigurationError
from app.storage.local_fs import get_storage

LIMIT = 64 * 1024 * 1024
REF2VA_LORA = "pika_h3_flex_ref2va_v1_bf16.safetensors"


class TelaError(Exception):
    pass


class Video(BaseModel):
    prompt: str = Field(min_length=1, max_length=10000)
    seconds: int = Field(default=15, ge=1, le=30)
    aspect: Literal["16:9", "9:16", "1:1"] = "9:16"
    megapixels: Literal["0.5", "0.7", "0.98", "1.5"] = "0.98"
    seed: int = Field(default=-1, ge=-1, le=2147483647)
    checkpoint: str = Field(default="auto", min_length=1, max_length=256, pattern=r"^[^/\\:]+$")


class Image(Video):
    aspect: Literal["16:9", "9:16", "1:1"] = "16:9"
    megapixels: Literal["4mp", "8mp", "16mp"] = "4mp"
    color_match: Literal["off", "reinhard"] = "off"


class Adapter(BaseModel):
    lora: str = Field(default="auto", min_length=1, max_length=256, pattern=r"^[^/\\:]+$")
    lora_strength: float = Field(default=1, ge=-4, le=4)


class Mask(BaseModel):
    mask_invert: bool = False
    mask_grow: int = Field(default=0, ge=0, le=128)
    mask_feather: int = Field(default=0, ge=0, le=128)
    denoise: float = Field(default=0.75, ge=0.05, le=1)
    facefix: bool = False


class Swap(Video):
    swap_engine: Literal["ref2va", "viggle_swap", "viggle_edit"] = "ref2va"
    duration_mode: Literal["preview_5s", "full"] = "preview_5s"
    start_sec: float = Field(default=0, ge=0, le=3600)
    target_desc: str = Field(default="", max_length=1000)
    role_desc: str = Field(default="", max_length=1000)


MODES = {
    "i2v": "图生视频", "t2v": "文生视频", "start_end": "首尾帧", "multiref": "多参考视频",
    "t2i": "文生图", "ref_image": "参考图生图", "image_inpaint": "图片局部重绘",
    "person_replace": "视频角色替换", "video_inpaint": "视频局部重绘",
    "viggle_edit": "Viggle 视频编辑", "last_frame": "尾帧引导视频",
}
IMAGES = {"t2i", "ref_image", "image_inpaint"}
SWAPS = {"person_replace", "viggle_edit"}


def artifact_kind(mode):
    return "image" if mode in IMAGES else "swap" if mode in SWAPS else "video"


def generation_params(params):
    mode = params.get("mode", "i2v")
    schema = Image if mode in IMAGES else Swap if mode in SWAPS else Video
    try:
        body = schema.model_validate(params).model_dump()
        if mode not in SWAPS:
            adapter = Adapter.model_validate(params)
            if adapter.lora != "auto":
                body.update(adapter.model_dump())
        if mode in ("image_inpaint", "video_inpaint"):
            body.update(Mask.model_validate(params).model_dump())
    except ValidationError:
        raise TelaError("请检查提示词、模型、分辨率、时长及重绘参数") from None
    if not body["prompt"].strip():
        pa = params.get("__prompt_assist") if isinstance(params, dict) else None
        allow_empty = (
            isinstance(pa, dict)
            and bool(pa.get("enabled"))
            and not bool(pa.get("applied"))
            and pa.get("use_images", True) is not False
            and mode not in ("t2i", "t2v", "video_inpaint")
        )
        if not allow_empty:
            raise TelaError("请填写生成提示词")
    if mode in IMAGES or mode in SWAPS:
        body.pop("seconds")
    if mode in SWAPS:
        body.pop("checkpoint")
        if mode == "viggle_edit":
            body["swap_engine"] = "viggle_edit"
        elif body["swap_engine"] == "viggle_edit":
            raise TelaError("请选择有效的换人引擎")
    return body


EXTENSIONS = {
    "image": {".png", ".jpg", ".jpeg", ".webp"},
    "video": {".mp4", ".mov", ".mkv"},
    "audio": {".wav", ".mp3", ".flac", ".m4a", ".ogg"},
}


def check_inputs(mode, kinds):
    if mode == "t2i" and kinds:
        raise TelaError("文生图不接收素材，请断开连线")
    if mode == "ref_image" and (not 1 <= len(kinds) <= 9 or set(kinds) != {"image"}):
        raise TelaError("参考图生图需要 1 至 9 张图片")
    if mode == "image_inpaint" and (not 2 <= len(kinds) <= 11 or set(kinds) != {"image"}):
        raise TelaError("依次连接原图、黑白遮罩及可选的参考图（最多 9 张）")
    if mode == "video_inpaint" and kinds not in (["video", "image"], ["video", "video"]):
        raise TelaError("请依次连接原视频和黑白遮罩（图片或视频）")
    if mode in SWAPS and (kinds.count("video") != 1 or not 1 <= kinds.count("image") <= 7
                          or len(kinds) != kinds.count("image") + 1):
        raise TelaError("需要一个驱动视频、一张角色图，可额外连接最多 6 张参考图")
    if mode == "last_frame" and kinds != ["image"]:
        raise TelaError("尾帧引导需要一张尾帧图片")
    if mode == "i2v" and kinds != ["image"]:
        raise TelaError("图生视频需要连入一张图片")
    if mode == "t2v" and kinds:
        raise TelaError("文生视频只使用提示词，请断开素材连线")
    if mode == "start_end" and kinds != ["image", "image"]:
        raise TelaError("首尾帧需要连入两张图片")
    if mode == "multiref":
        if not kinds or any(k not in EXTENSIONS for k in kinds):
            raise TelaError("请连接至少一份有效的图片、视频或音频素材")
        if kinds.count("image") > 9 or kinds.count("video") > 16 or kinds.count("audio") > 1:
            raise TelaError("多参考支持最多 9 张图片、16 段视频和 1 段音频")


def validate_task(db, task):
    params = task.params or {}
    mode = params.get("mode", "i2v")
    if not isinstance(mode, str) or mode not in MODES:
        raise TelaError("不支持的 Tela 生成模式")
    generation_params(params)
    station_id = params.get("__provider_config_id")
    ids = params.get("media_ids", [params["image_id"]] if "image_id" in params else [])
    if not isinstance(ids, list) or len(ids) > 26 or not all(
            type(v) is int and 0 < v < 2**31 for v in (station_id, *ids)):
        raise TelaError("请检查工作站和素材编号")
    station = db.get(TelaConnection, station_id)
    if not station or not station.enabled:
        raise TelaError("Tela 工作站不存在或已停用")
    kind = db.get(GenerationType, task.generation_type_id) if task.generation_type_id else None
    if not kind or kind.code != mode or not kind.enabled or kind.deleted_at:
        raise TelaError("请启用对应的生成类型")
    inputs = []
    for rid in ids:
        item = db.get(Resource, rid)
        if not task.user_id or not item or item.deleted_at or item.owner_id != task.user_id:
            raise TelaError("请连接属于当前用户的有效素材")
        if item.size > LIMIT:
            raise TelaError(f"素材 #{rid} 超过 Tela 的 64 MiB 上限")
        if Path(item.filename).suffix.lower() not in EXTENSIONS.get(item.media_type, set()):
            raise TelaError(f"素材 #{rid} 的格式不受 Tela 支持")
        inputs.append(item)
    check_inputs(mode, [r.media_type for r in inputs])
    return station, inputs


def slot_name(mode, index):
    slots = {"i2v": ("image",), "last_frame": ("last",), "start_end": ("first", "last"),
             "image_inpaint": ("canvas", "mask"), "video_inpaint": ("canvas", "mask"),
             "person_replace": ("video", "role"), "viggle_edit": ("video", "role")}.get(mode, ())
    return slots[index] if index < len(slots) else f"ref_{index - len(slots) + 1}"


def submission(mode, media):
    if mode in SWAPS:
        return {"video_media_id": media[0], "role_media_id": media[1], "extra_media_ids": media[2:]}
    if mode in ("image_inpaint", "video_inpaint"):
        result = {"submode": "inpaint", "canvas_media_id": media[0], "mask_media_id": media[1]}
        if media[2:]:
            result["ref_media_ids"] = media[2:]
        return result
    if mode in IMAGES:
        return {"submode": "standard", "ref_media_ids": media}
    if mode == "last_frame":
        return {"submode": "fl2va", "last_media_id": media[0]}
    if mode == "multiref":
        return {"submode": "multiref", "ref_media_ids": media}
    if mode == "start_end":
        return {"submode": "fl2va", "first_media_id": media[0], "last_media_id": media[1]}
    if mode == "t2v":
        return {"submode": "single"}
    return {"submode": "single", "single_media_id": media[0]}


def select_checkpoint(requested, models, mode="i2v"):
    family = "ref2va" if mode in ("multiref", "image_inpaint") else "fl2va"
    other = "fl2va" if family == "ref2va" else "ref2va"
    if requested != "auto":
        if requested not in models or (other in requested.lower() and family not in requested.lower()):
            raise TelaError("所选模型不可用或与当前模式不匹配")
        return requested
    return next((name for name in models if family in name.lower()
                 and not any(tag in name.lower() for tag in ("hybrid", other))), "auto")


class Studio:
    def __init__(self, station):
        self.endpoint = station.endpoint
        try:
            token = decrypt_api_key(station.token_encrypted)
        except AIConfigurationError:
            raise TelaError("请管理员重新保存 Tela 密钥") from None
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}

    def request(self, method, **kwargs):
        with httpx.Client(headers=self.headers, timeout=kwargs.pop("timeout", 15),
                          follow_redirects=False, trust_env=False) as client:
            res = client.post(self.endpoint, json={"id": 1, "jsonrpc": "2.0", "method": method, "params": kwargs})
        if res.status_code in (401, 403):
            raise TelaError("Tela 认证失败，请检查工作站密钥和访问设置")
        res.raise_for_status()
        try:
            result = res.json()["result"]
            if not isinstance(result, dict) or result.get("isError"):
                raise TelaError("Tela 未能执行请求，请在工作站检查任务和模型")
            if method == "tools/list":
                return {t["name"] for t in result["tools"]}
            data = json.loads(result["content"][0]["text"])
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (KeyError, TypeError, ValueError, IndexError):
            raise TelaError("Tela 返回格式异常，请核对版本和地址") from None

    def call(self, name, timeout=15, **arguments):
        return self.request("tools/call", name=name, arguments=arguments, timeout=timeout)

    def discover(self):
        tools = self.request("tools/list")
        needed = {"upload_media", "get_task_status", "cancel_task", "get_capabilities"}
        if not needed.issubset(tools):
            raise TelaError("工作站缺少生成所需的 MCP 工具")
        caps = self.call("get_capabilities")
        checkpoints = caps.get("checkpoints") or []
        return {"ready": "submit_video" in tools and caps.get("ready_for_video") is True,
                "image": "submit_image" in tools and caps.get("ready_for_image") is True,
                "ref2va": "submit_swap" in tools and caps.get("ready_for_swap") is True,
                "viggle_swap": "submit_swap" in tools and caps.get("has_viggle_remake_swap") is True,
                "viggle_edit": "submit_swap" in tools and caps.get("has_viggle_remake_edit") is True,
                "loras": [s for s in caps.get("loras") or [] if isinstance(s, str)
                          and re.fullmatch(r"[^/\\:\x00-\x1f]{1,244}\.safetensors", s, re.I)],
                "has_ref2va_lora": REF2VA_LORA in (caps.get("loras") or []),
                "models": [s for s in checkpoints if isinstance(s, str) and re.fullmatch(r"[^/\\:]{1,256}", s)],
                "gpu": str(caps.get("gpu_name") or "")[:120]}

    def choose_model(self, checkpoint, mode, lora="auto"):
        caps = self.discover()
        if mode in SWAPS:
            if not caps.get(checkpoint):
                raise TelaError("工作站未安装所需的换人或编辑模型")
            return {}
        if lora not in ("none", "auto"):
            family = ("ref2va" if mode in ("multiref", "image_inpaint")
                      else "image" if mode in IMAGES else "fl2va")
            if lora not in caps.get("loras", []) or any(
                    tag in lora.lower() and tag != family for tag in ("ref2va", "fl2va")):
                raise TelaError("所选 LoRA 不可用或与当前模式不匹配")
        if mode in IMAGES and mode != "image_inpaint":
            if not caps.get("image"):
                raise TelaError("工作站图片模型未就绪")
            models = [m for m in caps["models"] if "image" in m.lower()]
            if checkpoint != "auto" and checkpoint not in models:
                raise TelaError("所选图片模型不可用")
            return {"checkpoint": (models[0] if models else "auto") if checkpoint == "auto" else checkpoint}
        if mode == "image_inpaint":
            if not caps.get("image") or (checkpoint != "auto" and "ref2va" not in checkpoint.lower()):
                raise TelaError("图片重绘需要 Ref2VA 底座与 Pika LoRA")
        elif not caps["ready"]:
            raise TelaError("工作站视频模型未就绪")
        selected = select_checkpoint(checkpoint, caps["models"], mode)
        low = selected.lower()
        options = {"checkpoint": selected}
        if lora != "auto":
            return options
        if mode in ("multiref", "image_inpaint") or ("ref2va" in low and "fl2va" not in low):
            if not caps.get("has_ref2va_lora"):
                raise TelaError(f"工作站缺少 Ref2VA 默认 LoRA：{REF2VA_LORA}")
            options.update(lora=REF2VA_LORA, lora_strength=1.0)
        elif selected == "auto" or "ref2va" in low:
            options["lora"] = "none"
        return options

    def upload(self, key, suffix):
        data = get_storage().read(key)
        if not 0 < len(data) <= LIMIT:
            raise TelaError("素材为空或超过 64 MiB")
        result = self.call("upload_media", timeout=90, filename="reference" + suffix,
                           content_base64=base64.b64encode(data).decode("ascii"))
        media = result.get("media_id")
        if not isinstance(media, str) or not media.startswith("upload:"):
            raise TelaError("上传参考素材失败")
        return media

    def download(self, path):
        if not isinstance(path, str):
            raise TelaError("任务未返回产物地址")
        path = unquote(path)
        if (not re.fullmatch(r"/artifacts/(?:image|video|swap)/[^?#%\\]+", path)
                or ".." in path.split("/")):
            raise TelaError("产物路径无效")
        with httpx.Client(headers={"Authorization": self.headers["Authorization"]}, timeout=90,
                          trust_env=False, follow_redirects=False) as client:
            res = client.get(httpx.URL(self.endpoint).copy_with(path=quote(path)))
            res.raise_for_status()
            data = res.content
        if path.startswith("/artifacts/image/"):
            from PIL import Image as PILImage
            from io import BytesIO
            with PILImage.open(BytesIO(data)) as img:
                if img.format not in ("PNG", "JPEG", "WEBP"):
                    raise TelaError("返回的图片格式不支持")
                img.verify()
        elif data[4:8] != b"ftyp":
            raise TelaError("返回的文件不是 MP4 视频")
        return data
