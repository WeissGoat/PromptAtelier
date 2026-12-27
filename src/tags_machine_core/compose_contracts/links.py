"""派生时固定出图记录集合。清单只用于匹配扫描到的记录，不能指定读取文件的路径。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from .store import CONTRACT_ID_RE

SCHEMA = "tags-machine.contract-links/v1"
LINKS_DIR = ".contract_links"


def reset_times(request: dict) -> dict[str, float]:
    raw = request.get("frame_history_reset")
    if not isinstance(raw, dict):
        return {}
    return {key: value for key, value in raw.items() if isinstance(value, (int, float)) and value > 0}


def image_id(owner: str, image: dict, relative_path: str, stat: os.stat_result) -> str:
    """同一 PNG 可以被不同契约、帧、轮次复用，每次复用都有独立的出图记录。"""
    key = [owner, image["frame_id"], image["run"], relative_path, image.get("prompt_hash"),
           stat.st_size, stat.st_mtime_ns, image["created_at"] if image.get("reused") else None]
    return hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()


def summary(frames: dict, local: dict | None = None) -> dict:
    """图片按帧内路径计数。保留不同轮次记录，子契约已有同图时不重复计一张。"""
    total = records = 0
    for fid, images in frames.items():
        seen = {im["path"] for im in (local or {}).get(fid, [])}
        total += len({im["path"] for im in images} - seen)
        records += len(images)
    return {"frames": sum(bool(images) for images in frames.values()), "images": total, "records": records}


def capture(source: str, source_hash: str, target: str, frame_ids: list[str],
            results: dict, attempts: list[dict]) -> tuple[dict, dict]:
    """展平已有来源。后续读取不需要递归查父契约，也不会收录之后的新图。"""
    linked = results.get("linked", {})
    rows: dict[str, list] = {}
    for fid in frame_ids:
        images = results["frames"].get(fid, []) + linked.get("frames", {}).get(fid, [])
        if images:
            rows[fid] = images
    snapshots = {
        fid: {im["record_id"]: {"owner": im.get("source_contract_id", source), "picked": im["picked"]}
              for im in images}
        for fid, images in rows.items()
    }
    allowed = set(frame_ids)
    events = [dict(event, source_contract_id=source) for event in attempts
              if event["frame_id"] in allowed and event["status"] in {"failed", "cancelled"}]
    events.extend(event for event in linked.get("attempts", []) if event["frame_id"] in allowed)
    manifest = {
        "schema": SCHEMA, "target": target, "contract_id": source, "file_hash": source_hash,
        "captured_at": time.time(), "frames": snapshots, "attempts": events,
    }
    return manifest, {**summary(rows), "missing": linked.get("missing", 0), "attempts": len(events)}


def write(output: Path, manifest: dict) -> Path:
    # 随机且只写一次的文件。仅在写完后才发布引用它的契约。
    folder = output / LINKS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (uuid4().hex + ".json")
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8", delete=False) as stream:
            temp = Path(stream.name)
            json.dump(manifest, stream, ensure_ascii=False, separators=(",", ":"))
        temp.replace(path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)
    return path


def read(output: Path | None, target: str, origin: dict[str, Any]) -> dict:
    history_id = origin.get("history_id")
    if not isinstance(history_id, str) or not re.fullmatch("[0-9a-f]{32}", history_id):
        raise ValueError("关联记录 ID 无效")
    if output is None:
        raise FileNotFoundError
    path = output / LINKS_DIR / (history_id + ".json")
    if not path.resolve().is_relative_to(output.resolve()):
        raise ValueError("关联清单不在出图目录内")
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("target") != target
            or data.get("contract_id") != origin.get("contract_id") or data.get("file_hash") != origin.get("file_hash")
            or not isinstance(data.get("contract_id"), str) or not CONTRACT_ID_RE.fullmatch(data["contract_id"])
            or not isinstance(data.get("captured_at"), (int, float))
            or not isinstance(data.get("frames"), dict) or not isinstance(data.get("attempts"), list)):
        raise ValueError("关联记录不属于当前契约")
    for records in data["frames"].values():
        if not isinstance(records, dict) or not all(
            re.fullmatch("[0-9a-f]{64}", key) and isinstance(row, dict)
            and isinstance(row.get("owner"), str) and CONTRACT_ID_RE.fullmatch(row["owner"]) and row["owner"] != target
            for key, row in records.items()
        ):
            raise ValueError("关联记录格式错误")
    if not all(isinstance(row, dict) and isinstance(row.get("frame_id"), str)
               and isinstance(row.get("source_contract_id"), str) and isinstance(row.get("at"), (float, int))
               and row.get("status") in ("failed", "cancelled") for row in data["attempts"]):
        raise ValueError("关联任务格式错误")
    return data
