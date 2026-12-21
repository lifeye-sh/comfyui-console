"""支持 HTTP Range (206 Partial Content) 的本地文件流式响应。

Starlette < 0.40 的 FileResponse 不处理 Range 头，导致 <video>/<audio>
无法按需分块加载与拖动进度条。本模块在带 Range 头时分块流式输出 206，
无 Range 头时回退到标准 FileResponse（保留 ETag / 304）并声明 Accept-Ranges: bytes。
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

from fastapi import Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from app.config import settings

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_CHUNK_SIZE = 256 * 1024  # 256 KiB


def build_accel_redirect_response(
    path: str | Path,
    *,
    storage_root: str | Path | None = None,
    media_type: str | None = None,
    headers: dict[str, str] | None = None,
) -> Response | None:
    """开启 Nginx X-Accel-Redirect 时返回内部重定向响应，将大文件与 Range 零拷贝移交 Nginx。"""
    prefix = (settings.accel_redirect_prefix or "").strip().rstrip("/")
    if not prefix or not storage_root:
        return None
    try:
        rel_path = Path(path).resolve().relative_to(Path(storage_root).resolve())
    except ValueError:
        return None
    rel_posix = rel_path.as_posix().lstrip("/")
    if not rel_posix:
        return None
    encoded = quote(rel_posix, safe="/")
    resp_headers = {**(headers or {}), "X-Accel-Redirect": f"{prefix}/{encoded}"}
    return Response(status_code=200, media_type=media_type, headers=resp_headers)


def build_static_file_response(
    path: str | Path,
    *,
    storage_root: str | Path | None = None,
    media_type: str | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    accel = build_accel_redirect_response(
        path,
        storage_root=storage_root,
        media_type=media_type,
        headers=headers,
    )
    if accel is not None:
        return accel
    return FileResponse(path, media_type=media_type, headers=headers)


def _iter_file_range(path: str | Path, start: int, length: int) -> Iterator[bytes]:
    remaining = length
    with open(path, "rb") as fh:
        fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(_CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def build_range_file_response(
    path: str | Path,
    request: Request,
    *,
    storage_root: str | Path | None = None,
    media_type: str | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    accel = build_accel_redirect_response(
        path,
        storage_root=storage_root,
        media_type=media_type,
        headers=headers,
    )
    if accel is not None:
        return accel

    base_headers = {"Accept-Ranges": "bytes", **(headers or {})}
    range_header = (request.headers.get("range") or "").strip()
    if not range_header:
        return FileResponse(path, media_type=media_type, headers=base_headers)

    file_size = os.path.getsize(path)
    match = _RANGE_RE.match(range_header)
    if not match or file_size <= 0:
        # 多段 Range 或空文件回退整文件返回（仍保证规范兼容）
        return FileResponse(path, media_type=media_type, headers=base_headers)

    raw_start, raw_end = match.group(1), match.group(2)
    if raw_start == "" and raw_end == "":
        return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})

    if raw_start == "":
        suffix = int(raw_end)
        if suffix <= 0:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
        start = max(0, file_size - suffix)
        end = file_size - 1
    else:
        start = int(raw_start)
        end = int(raw_end) if raw_end != "" else file_size - 1
        if start >= file_size or end < start:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
        end = min(end, file_size - 1)

    content_length = end - start + 1
    resp_headers = {
        **base_headers,
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Content-Length": str(content_length),
    }
    return StreamingResponse(
        _iter_file_range(path, start, content_length),
        status_code=206,
        media_type=media_type or "application/octet-stream",
        headers=resp_headers,
    )
