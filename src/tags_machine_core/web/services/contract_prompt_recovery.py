"""Recover editable pre-render prompts for contract images made before PNG snapshots."""

import json
import logging
import sqlite3
from pathlib import Path

from tags_machine_core.verification.image_params import read_png_text_chunks
from tags_machine_core.web.services.generate_batch import GENERATE_BATCH_JOB

logger = logging.getLogger(__name__)


def submission_key(contract_id, frame_id, digest, run, path):
    stat = Path(path).stat()
    return contract_id, frame_id, digest, run, path, stat.st_size, stat.st_mtime_ns


def recover_submission(jobs, history, contract_id, frame_id, digest, run, path, *, target_id=None):
    key = submission_key(contract_id, frame_id, digest, run, path)
    cached = history.image_submission(key) if history else None
    result = cached or submitted_image_prompts(jobs, contract_id, frame_id, digest, run, path)
    if result and history:
        entries = [] if cached else [(key, result)]
        if target_id and target_id != contract_id:
            # 旧图实际提交的词可能已经合并换行。子帧保存后也要能认出这一版。
            entries.append(((target_id, *key[1:]), result))
        try:
            if entries:
                history.record_image_submissions(entries)
        except (OSError, sqlite3.Error):
            logger.exception("Cannot archive contract image submission")
    return result


def _png_prompts(path: Path):
    """Include both main and per-character captions, before comparing two renders."""
    try:
        chunks = read_png_text_chunks(path)
        params = json.loads(chunks.get("Comment") or "{}")
        trace = json.loads(chunks.get("tags_machine_core") or "{}")
        positive = params.get("prompt") or chunks.get("Description")
        if not positive or not isinstance(params.get("uc"), str):
            return None
        return (trace["contract"]["artist"], positive, chunks.get("Description"), params["uc"],
                params.get("v4_prompt"), params.get("v4_negative_prompt"))
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None


def _job_submissions(jobs, job, identity, selected=None):
    batch = None
    for row in (job.result or {}).get("items", []):
        if (row.get("labels") or {}).get("frame") not in (None, identity[1]):
            continue
        paths = [Path(img["path"]) for img in row.get("images") or [] if img.get("path")]
        if not paths or (selected is not None and selected not in paths):
            continue
        if batch is None:
            try:
                batch = jobs.request_of(job.id) or {}
            except (OSError, ValueError, KeyError):
                return
        items = batch.get("items") or []
        index = row.get("index")
        if not isinstance(index, int) or not 0 <= index < len(items):
            continue
        request = items[index].get("compose_request") or {}
        compose = request.get("compose") or {}
        trace = compose.get("contract") or {}
        if (trace.get("id"), trace.get("frame_id"), trace.get("prompt_hash")) != identity:
            continue
        render = (request.get("render") or {}).get("params") or {}
        if (render.get("character_prompts") or {}).get("captions"):
            continue  # Historical caption lists lack contract character IDs.
        submitted = compose.get("agent_result") or {}
        if submitted.get("positive"):
            yield paths, (submitted["positive"], submitted.get("negative") or "")


def submitted_image_prompts(jobs, contract_id, frame_id, digest, run, path):
    """Prefer the image's own job. A sibling must also match the PNG's final captions."""
    selected = Path(path)
    identity = contract_id, frame_id, digest
    others = []
    for job in jobs.list(name=GENERATE_BATCH_JOB, limit=500):
        if Path((job.result or {}).get("output_dir") or "").name != run:
            others.append(job)
            continue
        for _, (positive, negative) in _job_submissions(jobs, job, identity, selected):
            return {"source": "submitted", "prompts": {"positive": positive, "negative": negative}}

    expected = _png_prompts(selected)
    if expected is None:
        return None
    matches = set()
    for job in others:
        for paths, prompts in _job_submissions(jobs, job, identity):
            if any(_png_prompts(candidate) == expected for candidate in paths):
                matches.add(prompts)
                if len(matches) > 1:
                    return None
    if matches:
        positive, negative = matches.pop()
        return {"source": "matched_submission", "prompts": {"positive": positive, "negative": negative}}
    return None
