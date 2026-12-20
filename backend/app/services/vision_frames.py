"""Local image previews for multimodal requests."""
def sample_frames(resource):
    import base64
    import subprocess
    from app.storage.local_fs import get_storage

    storage = get_storage()
    if not storage.exists(resource.storage_key):
        raise ValueError("素材文件不存在")
    path = str(storage.abs_path(resource.storage_key))
    times = [0]
    if resource.media_type == "video":
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "csv=p=0", path], capture_output=True, check=True, timeout=10)
        duration = float(probe.stdout)
        times += [duration * ratio for ratio in (.33, .66, .94)]
    frames = []
    for sec in times:
        seek = ["-ss", f"{sec:.3f}"] if sec else []
        result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *seek, "-i", path,
                                 "-frames:v", "1", "-vf", "scale=768:768:force_original_aspect_ratio=decrease",
                                 "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                                capture_output=True, check=True, timeout=15)
        if result.stdout:
            frames.append("data:image/jpeg;base64," + base64.b64encode(result.stdout).decode("ascii"))
    if not frames:
        raise ValueError("no frames")
    return frames
