# -*- coding: utf-8 -*-
"""批量恢复 data/resources 误删文件：从 ComfyUI /history 按 prompt_id 反查产物名重拉。

用法（backend 目录、本机 python，X utf8）：
    python -X utf8 scripts/restore_from_comfyui.py [--limit N] [--dry-run]

原理：resources (direction='output') ∩ task_resources ∩ tasks(kind?任何带 prompt_id)
     → 对每个缺失 storage_key 的资源：
       task.prompt_id → GET {COMFY}/history/{prompt_id} → outputs 里按文件名匹配
       → GET {COMFY}/view?filename&subfolder&type=output → 写回 storage_key（原路径）
       → 用 build_image_thumbnail 生成 thumb（image 类）。
幂等：文件已存在跳过；失败记录不中断，最后汇总。
"""
import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

import sqlalchemy

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import SessionLocal  # noqa: E402
from app.models import Resource  # noqa: E402
from app.storage.local_fs import get_storage  # noqa: E402

COMFY = os.environ.get("COMFY_BASE", "http://192.168.3.51:8188")


def http_json(url, timeout=30):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def comfy_view(node_base, filename, subfolder, out):
    q = urllib.parse.urlencode({"filename": filename, "subfolder": subfolder, "type": "output"})
    url = f"{node_base.rstrip('/')}/view?{q}"
    with urllib.request.urlopen(url, timeout=600) as r:
        return r.read()


def find_output_entry(history, filename):
    """在 history['outputs'] 里找文件名匹配的 (filename, subfolder)。"""
    outputs = history.get("outputs") or {}
    for _nid, entries in outputs.items():
        for key in ("images", "videos", "audio", "gifs"):
            for item in entries.get(key) or []:
                if item.get("filename") == filename:
                    return item.get("filename"), item.get("subfolder", ""), item.get("type", "output")
    return None


def restore_one(s, resource, node_base):
    db = SessionLocal()
    try:
        prompt_id_row = db.execute(
            sqlalchemy.text(
                "select t.prompt_id from task_resources tr join tasks t on t.id = tr.task_id "
                "where tr.resource_id = :rid and t.prompt_id is not null and t.prompt_id != '' "
                "order by t.id desc limit 1"
            ),
            {"rid": resource.id},
        ).fetchone()
    finally:
        db.close()
    if not prompt_id_row:
        return "no_prompt_id"
    prompt_id = prompt_id_row[0]
    try:
        history = http_json(f"{COMFY}/history/{prompt_id}")
    except Exception as exc:  # noqa: BLE001
        return f"history_fail:{exc.__class__.__name__}"
    entry = find_output_entry(history, resource.filename)
    if not entry:
        return "history_no_entry"
    filename, subfolder, _type = entry
    try:
        data = comfy_view(node_base, filename, subfolder, None)
    except Exception as exc:  # noqa: BLE001
        return f"view_fail:{exc.__class__.__name__}"
    if resource.sha256 and hashlib.sha256(data).hexdigest() != resource.sha256:
        return "sha_mismatch"
    target = s.abs_path(resource.storage_key)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "wb") as fh:
        fh.write(data)
    # image 类补 thumb
    if resource.media_type == "image" and resource.thumb_key:
        try:
            from PIL import Image
            from app.services.resource_service import build_image_thumbnail

            thumb_bytes, _, _ = build_image_thumbnail(data)
            tpath = s.abs_path(resource.thumb_key)
            os.makedirs(os.path.dirname(tpath), exist_ok=True)
            with open(tpath, "wb") as fh:
                fh.write(thumb_bytes)
        except Exception as exc:  # noqa: BLE001
            return f"file_ok_thumb_fail:{exc.__class__.__name__}"
    return "restored"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="max resources to attempt this run")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--sleep", type=float, default=0.05, help="seconds between requests")
    args = parser.parse_args()

    s = get_storage()
    db = SessionLocal()
    try:
        rows = db.execute(
            sqlalchemy.text(
                "select distinct r.id from resources r "
                "join task_resources tr on tr.resource_id = r.id "
                "join tasks t on t.id = tr.task_id "
                "where r.direction='output' and r.media_type in ('image','video','audio') "
                "and t.prompt_id is not null and t.prompt_id != '' order by r.id"
            )
        ).fetchall()
    finally:
        db.close()
    ids = [r[0] for r in rows]
    print(f"candidates: {len(ids)}")
    if args.dry_run:
        return

    ok = skip = fail = 0
    failures = {}
    attempted = 0
    t0 = time.time()
    for rid in ids:
        if args.limit and attempted >= args.limit:
            break
        db = SessionLocal()
        try:
            r = db.get(Resource, rid)
            if r is None:
                continue
            if s.exists(r.storage_key):
                skip += 1
                continue
            # 找该资源的 ComfyUI 节点 base：任务 → batch → workflow？简化：直接用默认 COMFY
            node_base = COMFY
            attempted += 1
            result = restore_one(s, r, node_base)
        finally:
            db.close()
        if result == "restored":
            ok += 1
        else:
            fail += 1
            failures.setdefault(result.split(":")[0], []).append(rid)
        if attempted % 50 == 0:
            rate = attempted / max(time.time() - t0, 1)
            print(f"progress: attempted={attempted} ok={ok} fail={fail} skip={skip} rate={rate:.1f}/s")
        time.sleep(args.sleep)

    print(f"DONE attempted={attempted} ok={ok} fail={fail} skip={skip} elapsed={time.time()-t0:.0f}s")
    for code, rids in sorted(failures.items(), key=lambda kv: -len(kv[1])):
        print(f"  {code}: {len(rids)} e.g. {rids[:8]}")


if __name__ == "__main__":
    main()
