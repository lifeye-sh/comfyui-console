"""Bidirectional translation tracking for short canvas masks."""
import io
import json
import math
import subprocess
from fractions import Fraction

from PIL import Image, ImageChops

RATE = 12
GRID = (160, 96)


def track(frames, bbox, anchor):
    """Match the marked region and its boundary against the reference frame."""
    x, y, right, bottom = bbox
    region = (max(0, x - 3), max(0, y - 3), min(GRID[0], right + 3), min(GRID[1], bottom + 3))
    template = frames[anchor].crop(region)
    offsets = [(0, 0)] * len(frames)
    for direction in (1, -1):
        dx = dy = 0
        for i in range(anchor + direction, len(frames) if direction == 1 else -1, direction):
            def cost(point):
                a, b = point
                box = (region[0] + a, region[1] + b, region[2] + a, region[3] + b)
                delta = ImageChops.difference(template, frames[i].crop(box))
                distance = sum(v * n for v, n in enumerate(delta.histogram()) if n)
                return distance, abs(a - dx) + abs(b - dy)
            for step in (3, 1):
                dx, dy = min(((dx + a * step, dy + b * step)
                              for a in range(-2, 3) for b in range(-2, 3)), key=cost)
            offsets[i] = (dx, dy)
    return offsets


def render(video_path, mask_path, time):
    info = json.loads(subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=avg_frame_rate,duration:format=duration", "-of", "json", str(video_path)
    ], check=True, capture_output=True, timeout=10).stdout)
    stream = info["streams"][0]
    duration = float(stream.get("duration") or info["format"]["duration"])
    rate = Fraction(stream["avg_frame_rate"])
    if not 0 < duration <= 30 or not 0 < rate <= 60 or time > duration + .1:
        raise ValueError("需要 30 秒以内、最高 60 fps 的视频")
    with Image.open(mask_path) as image:
        w, h = image.size
        if image.format != "PNG" or max(w, h) > 4096 or w * h > 9000000:
            raise ValueError("遮罩需为不超过 900 万像素的 PNG")
        mask = image.convert("L")
    bbox = mask.resize(GRID).point(lambda v: 255 if v > 64 else 0).getbbox()
    if not bbox:
        raise ValueError("请先绘制清晰的遮罩区域")
    raw = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(video_path), "-t", str(duration),
        "-vf", f"fps={RATE},scale={GRID[0]}:{GRID[1]}", "-pix_fmt", "gray",
        "-frames:v", str(30 * RATE), "-f", "rawvideo", "-"
    ], capture_output=True, timeout=45, check=True).stdout
    stride = GRID[0] * GRID[1]
    frames = [Image.frombytes("L", GRID, raw[i:i+stride]) for i in range(0, len(raw), stride)]
    if not frames:
        raise ValueError("无法提取跟踪画面")
    offsets = track(frames, bbox, min(len(frames)-1, round(time * RATE)))
    mask.thumbnail((960, 960))
    buf = io.BytesIO()
    for dx, dy in offsets:
        shifted = Image.new("L", mask.size)
        shifted.paste(mask, (round(dx * mask.width / GRID[0]), round(dy * mask.height / GRID[1])))
        shifted.save(buf, "PNG", compress_level=1)
    w, h = w + w % 2, h + h % 2
    data = subprocess.run([
        "ffmpeg", "-v", "error", "-f", "image2pipe", "-framerate", str(RATE), "-i", "-",
        "-vf", f"scale={w}:{h},tpad=stop_mode=clone:stop_duration=1,fps={rate}",
        "-t", str(duration), "-c:v", "libx264", "-preset", "veryfast", "-crf", "12",
        "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "-"
    ], input=buf.getvalue(), capture_output=True, check=True, timeout=90).stdout
    if not data or len(data) > 64 * 1024**2:
        raise ValueError("跟踪输出为空或超过 64 MiB")
    return data, w, h, math.ceil(duration)
