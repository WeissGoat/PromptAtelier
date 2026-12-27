"""Reuse an immutable review dispatch, scoped to the selected material and review round."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from tags_machine_core.file_lock import file_lock


def _digest(data: Any) -> str:
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def review_key(*, candidates: dict, prev_report: Path | None, **inputs: Any) -> str:
    # Hash the actual selection, including reference images. Job progress, temporary
    # JSON filenames and the growing list of other reviews must not change this key.
    files = {str(Path(c["path"]).resolve()) for group in candidates.values() for c in group}
    if prev_report:
        files.add(str(prev_report.resolve()))
    hashes = {p: _file_hash(Path(p)) if Path(p).is_file() else None for p in files}
    return _digest([1, inputs, candidates, str(prev_report.resolve()) if prev_report else None, hashes])


def prevent_stale_replay(directory: Path, *, candidates: dict, targets: list, context: list,
                         refs: list, guidance: str | None, prev_report: Path | None,
                         review_round: str | None, artist: str | None, sheets: bool, per_frame: int) -> None:
    """A replayed finished job can become stale after the reviewer revises the prompts.

    A changed contract invalidates the old pack. Don't silently pair the *same*
    historical images with the new prompts. Version-2 gates predate the index,
    so compare their recorded per-file run, path, prompt hash and timestamp.
    """
    if not any(c.get("current") is False for group in candidates.values() for c in group):
        return

    def identity(image):
        # Compact context representatives can omit creation time and prompt hash.
        return (image["path"], image.get("run"), image.get("prompt_hash"), image.get("created_at"))

    images = {identity(c): c.get("current") for group in candidates.values() for c in group}
    for path in sorted((directory / "packs").glob("image_r*/.gates/*.gate.json")):
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            filters = old["filters"]
            if not (filters.get("explicit_images") and filters.get("artist") == artist
                    and old.get("review_round") == review_round and old["target_frames"] == targets
                    and old["context_frames"] == context and old.get("ref_frames", []) == refs
                    and old.get("guidance") == ((guidance or "").strip() or None)
                    and old.get("prev_report") == (str(prev_report.resolve()) if prev_report else None)
                    and bool(old.get("sheet_paths")) == sheets and old["per_frame"] == max(1, per_frame)):
                continue
            prior = {identity(c): c.get("current") for group in old["candidates_meta"].values() for c in group}
            report = directory / "reports" / (path.parents[1].name + ".md")
        except (KeyError, ValueError, OSError, TypeError, AttributeError):
            continue  # unrelated or incomplete older dispatch
        if (images.keys() == prior.keys() and any(prior[k] and images[k] is False for k in images)
                and report.is_file() and report.stat().st_size):
            raise ValueError(f"相同旧图已有复核报告 {report}，当前词版已变化。请换用新图；明确重审用 --force-new。")


def _artifacts(result: dict, gate: Path | None) -> dict:
    paths = [result["pack_path"], *result.get("sheets", [])]
    digests = {p: _file_hash(Path(p)) for p in paths}
    if gate:
        # Unlock fills in the second-stage fields. Check the original dispatch
        # independently, without revealing its contents to the blind reviewer.
        with file_lock(gate.with_suffix(".lock"), timeout=15):
            metadata = json.loads(gate.read_text(encoding="utf-8"))
        if metadata.get("unlocked_at"):
            for key in ("blind_locked_path", "context_pack_path"):
                if not Path(metadata[key]).stat().st_size:
                    raise ValueError("empty second-stage artifact")
        for key in ("blind_locked_path", "blind_sha256", "locked_blind_summary", "context_pack_path", "unlocked_at", "review_id"):
            metadata.pop(key, None)
        digests[str(gate)] = _digest(metadata)
    return digests


def publish_once(directory: Path, key: str, build: Callable[[], dict], *,
                 gate_for: Callable[[Path], Path] | None, force_new: bool) -> dict:
    """Serialize identical requests across processes. Only a fully written pack is reusable."""
    index = directory / ".pack_index" / f"{key}.json"
    with file_lock(index.with_suffix(".lock")):
        reused = not force_new and index.exists()
        if reused:
            try:
                receipt = json.loads(index.read_text(encoding="utf-8"))
                result = receipt["result"]
                gate = gate_for(Path(result["pack_path"])) if gate_for else None
                if result["review_key"] != key or receipt["artifacts"] != _artifacts(result, gate):
                    raise ValueError("review artifacts changed")
            except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
                raise ValueError(f"复核包缺失或已损坏，核查后可用 --force-new 新建。索引 {index}") from exc
        else:
            result = build()
            result["review_key"] = key
            gate = gate_for(Path(result["pack_path"])) if gate_for else None
            receipt = {"result": result, "artifacts": _artifacts(result, gate)}
            temporary = index.with_suffix(f".{uuid4().hex}.tmp")
            try:
                temporary.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
                os.replace(temporary, index)
            finally:
                temporary.unlink(missing_ok=True)
        report = Path(result["suggested_report_path"])
        present = report.is_file() and report.stat().st_size > 0
        status = {"report_exists": present, "review_status": "pending_review"}
        if present:
            from .review_delivery import validate
            try:
                receipt = validate(Path(result["pack_path"]))
                status.update(review_status="verified", review_id=receipt["review_id"],
                              report_sha256=receipt["report_sha256"])
            except (KeyError, OSError, TypeError, ValueError) as exc:
                status.update(review_status="needs_check", review_error=str(exc))
        return {**result, "reused": reused, **status}
