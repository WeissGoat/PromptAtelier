"""出图复核（给 Agent 用的 `contract results` / `contract review`）。

- results：每帧的出图状态（有图 / 缺图 / 只有旧提示词的图 / 最近一次失败 / 排队中）、最新一轮的图、各轮次；
  失败原因来自 Web 出图任务记录（`<output_dir>/.web/jobs`）。
- review：在 results 之上挑每帧代表图、检查 PNG 元数据（画幅、负面词冲突、参数是否一致）、
  汇总提示词校验里的连续性问题，可选生成联系表（总览 + 每帧全部候选）。
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from tags_machine_core.verification.image_params import read_image_parameters

from .prompts import _request_lines, image_reviewer_guide, prompt_reviewer_guide
from .selection import select_frames, select_frames_with_context
from .tokens import tag_keys

if TYPE_CHECKING:
    from .service import ContractService


JOBS_DIR = Path(".web") / "jobs"
REVIEW_DIR = ".contract_review"
PROMPT_REVIEW_VALIDATORS = ("identity_anchor", "frame_novelty", "character_count", "tag_conflict")
# 契约里出现这些词时按成人内容处理：负面词里的 nsfw 会和它打架。
ADULT_HINTS = frozenset({
    "nsfw", "explicit", "sex", "nude", "completely_nude", "nipples", "pussy", "penis", "vaginal", "anal",
    "cum", "fellatio", "paizuri", "masturbation", "sex_from_behind", "missionary", "cowgirl_position",
})
STATUS_ORDER = ("failed", "missing", "stale", "pending", "ok")
STATUS_LABELS = {"ok": "有图", "missing": "缺图", "stale": "只有旧提示词的图", "failed": "最近一次失败", "pending": "排队 / 进行中"}


# ---------------------------------------------------------------------------
# 出图任务记录
# ---------------------------------------------------------------------------


def generation_attempts(output_dir: Path | None, contract_id: str) -> list[dict[str, Any]]:
    """Web 出图任务里属于这份契约的每一项：帧、画风、状态、错误、时间。"""
    if output_dir is None:
        return []
    jobs = Path(output_dir) / JOBS_DIR
    if not jobs.is_dir():
        return []
    attempts: list[dict[str, Any]] = []
    for request_path in jobs.glob("*.request.json"):
        job_path = request_path.with_name(request_path.name.replace(".request.json", ".json"))
        try:
            request = json.loads(request_path.read_text(encoding="utf-8"))
            job = json.loads(job_path.read_text(encoding="utf-8")) if job_path.is_file() else {}
        except (OSError, ValueError):
            continue
        if not isinstance(request, dict):
            continue
        requested = request.get("items") or []
        if not any(_item_contract(item).get("id") == contract_id for item in requested):
            continue
        results = (job.get("result") or {}).get("items") or []
        by_index = {item.get("index"): item for item in results if isinstance(item, dict)}
        job_status = job.get("status") or "queued"
        run = Path(str(request.get("output_dir") or "")).name
        for index, item in enumerate(requested):
            trace = _item_contract(item)
            if trace.get("id") != contract_id:
                continue
            result = by_index.get(index) or {}
            status = result.get("status") or ("queued" if job_status in {"queued", "running"} else "cancelled")
            if status in {"queued", "running"} and job_status not in {"queued", "running"}:
                status = "cancelled"
            attempts.append({
                "job": job.get("id") or request_path.name.split(".")[0],
                "run": run,
                "frame_id": str(trace.get("frame_id") or ""),
                "artist": trace.get("artist"),
                "prompt_hash": trace.get("prompt_hash"),
                "status": status,
                "error": short_error(result.get("error")),
                "at": float(result.get("finished_at") or result.get("started_at") or job.get("updated_at") or 0),
            })
    return attempts


def _item_contract(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    compose = (item.get("compose_request") or {}).get("compose") or {}
    trace = compose.get("contract")
    return trace if isinstance(trace, dict) else {}


def short_error(error: Any) -> str | None:
    if not error:
        return None
    text = str(error)
    if "Just a moment" in text:
        text = re.sub(r"<!DOCTYPE.*", "Cloudflare 拦截页（稍后重试）", text, flags=re.S | re.I)
    text = re.sub(r"<!DOCTYPE.*|<html.*", "（HTML 页面）", text, flags=re.S | re.I)
    text = " ".join(text.split())
    return text[:200] + ("…" if len(text) > 200 else "")


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------


def results_report(
    service: "ContractService",
    contract_id: str,
    *,
    frames: str | None = None,
    artist: str | None = None,
    current_only: bool = False,
    all_images: bool = False,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    detail = detail or service.detail(contract_id)
    if "parse_error" in detail:
        raise ValueError(detail["parse_error"])
    results = service.results(contract_id, detail)
    attempts = [item for item in generation_attempts(service.output_dir, contract_id) if not artist or item["artist"] == artist]
    by_frame_attempts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for attempt in attempts:
        by_frame_attempts[attempt["frame_id"]].append(attempt)
    phases = _member_phases(detail)

    items: list[dict[str, Any]] = []
    for frame in select_frames(detail["frames"], frames):
        # 状态按这个画风的全部图算；current_only 只影响列出哪些图（否则只有旧图的帧会被当成缺图）。
        everything = [image for image in results["frames"].get(frame["id"], []) if not artist or image.get("artist") == artist]
        images = [image for image in everything if not current_only or image["current"]]
        rounds = _rounds(images)
        entry: dict[str, Any] = {"id": frame["id"], "title": frame["title"]}
        if phases.get(frame["id"]):
            entry["phase"] = phases[frame["id"]]
        status, failure, pending = _frame_status(everything, by_frame_attempts.get(frame["id"], []))
        entry.update(
            status=status,
            images=len(images),
            current=sum(1 for image in images if image["current"]),
            picked=sum(1 for image in images if image["picked"]),
            rounds=len(rounds),
        )
        if failure:
            entry["failure"] = failure
        if pending:
            entry["pending"] = pending
        shown = images if all_images else (rounds[0]["images"] if rounds else [])
        entry["latest_round" if not all_images else "all_images"] = [_compact_image(image) for image in shown]
        items.append(entry)

    counts = Counter(item["status"] for item in items)
    return {
        "id": contract_id,
        "title": detail["request"].get("title") or "",
        "frame_count": len(detail["frames"]),
        "frames_shown": len(items),
        "filters": {"artist": artist, "current_only": current_only},
        "counts": {status: counts.get(status, 0) for status in STATUS_ORDER},
        "status_labels": STATUS_LABELS,
        "images": sum(item["images"] for item in items),
        "runs": _runs(results, attempts, artist=artist),
        "frames": items,
    }


def _member_phases(detail: dict[str, Any]) -> dict[str, str]:
    sources = detail.get("sources") or {}
    group = sources.get("action_group") or {}
    references = sources.get("references") or {}
    by_index = {member["index"]: (member.get("classify") or {}).get("phase") for member in group.get("members") or []}
    phases: dict[str, str] = {}
    for frame in detail["frames"]:
        phase = by_index.get(frame.get("member_index"))
        if not phase and frame.get("source"):
            ref_member = references.get(frame["source"]) or {}
            phase = (ref_member.get("classify") or {}).get("phase")
        if phase:
            phases[frame["id"]] = phase
    return phases


def _rounds(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按「结果目录 + 画风」分轮，最新的一轮在前（和 Web 故事板一致）。"""
    rounds: dict[str, dict[str, Any]] = {}
    for image in images:
        key = f"{image['run']}|{image.get('artist') or ''}"
        rounds.setdefault(key, {"run": image["run"], "artist": image.get("artist"), "images": []})["images"].append(image)
    return sorted(rounds.values(), key=lambda item: max(image["created_at"] for image in item["images"]), reverse=True)


def _frame_status(images: list[dict[str, Any]], attempts: list[dict[str, Any]]) -> tuple[str, dict[str, Any] | None, int]:
    pending = sum(1 for item in attempts if item["status"] in {"queued", "running"})
    finished = [item for item in attempts if item["status"] in {"succeeded", "failed"}]
    newest_image = max((image["created_at"] for image in images), default=0.0)
    failure = None
    if finished:
        last = max(finished, key=lambda item: item["at"])
        if last["status"] == "failed" and last["at"] >= newest_image:
            failure = {key: last[key] for key in ("run", "artist", "error")}
            failure["at"] = _time(last["at"])
    if failure:
        return "failed", failure, pending
    if pending and not images:
        return "pending", None, pending
    if not images:
        return "missing", None, pending
    if not any(image["current"] for image in images):
        return "stale", None, pending
    return "ok", None, pending


def _runs(results: dict[str, Any], attempts: list[dict[str, Any]], *, artist: str | None) -> list[dict[str, Any]]:
    runs: dict[str, dict[str, Any]] = {}
    for images in results["frames"].values():
        for image in images:
            if artist and image.get("artist") != artist:
                continue
            run = runs.setdefault(image["run"], {"run": image["run"], "images": 0, "frames": set(), "artists": set(), "started": image["created_at"], "failed": 0, "pending": 0})
            run["images"] += 1
            run["frames"].add(image["frame_id"])
            run["artists"].add(image.get("artist") or "")
            run["started"] = min(run["started"], image["created_at"])
    for attempt in attempts:
        run = runs.setdefault(attempt["run"], {"run": attempt["run"], "images": 0, "frames": set(), "artists": set(), "started": attempt["at"], "failed": 0, "pending": 0})
        if attempt["status"] == "failed":
            run["failed"] += 1
        elif attempt["status"] in {"queued", "running"}:
            run["pending"] += 1
        run["artists"].add(attempt["artist"] or "")
    ordered = sorted(runs.values(), key=lambda item: item["started"], reverse=True)
    return [
        {
            "run": item["run"],
            "started": _time(item["started"]),
            "images": item["images"],
            "frames": len(item["frames"]),
            "artists": sorted(name for name in item["artists"] if name),
            **({"failed": item["failed"]} if item["failed"] else {}),
            **({"pending": item["pending"]} if item["pending"] else {}),
        }
        for item in ordered
    ]


def _compact_image(image: dict[str, Any]) -> dict[str, Any]:
    item = {"path": image["path"], "run": image["run"], "artist": image.get("artist"), "seed": image.get("seed")}
    if not image["current"]:
        item["stale"] = True
    if image["picked"]:
        item["picked"] = True
    return item


def _time(seconds: float) -> str:
    return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M") if seconds else ""


# ---------------------------------------------------------------------------
# review
# ---------------------------------------------------------------------------


def _is_current_image(image: dict[str, Any]) -> bool:
    return bool(image["current"]) if "current" in image else not bool(image.get("stale"))


def _build_reviewed_entry(entry: dict[str, Any], candidates: list[dict[str, Any]], *, per_frame: int) -> dict[str, Any]:
    item = {key: entry[key] for key in entry}
    item["images"] = len(candidates)
    item["current"] = sum(1 for image in candidates if _is_current_image(image))
    item["picked"] = sum(1 for image in candidates if image.get("picked"))
    item["representative"] = candidates[0]["path"] if candidates else None
    item["candidates"] = [image["path"] for image in candidates[:per_frame]]
    return {**item, "_images": candidates}


def _build_review_payload(
    service: "ContractService",
    contract_id: str,
    detail: dict[str, Any],
    report: dict[str, Any],
    reviewed: list[dict[str, Any]],
    *,
    sheets: bool,
    out_dir: Path | None,
    per_frame: int,
) -> dict[str, Any]:
    frame_details = {frame["id"]: frame for frame in detail["frames"]}
    audit = _audit(reviewed, frame_details, adult=_is_adult(detail))
    shown = {entry["id"] for entry in reviewed}
    prompt_issues = [
        {"frame_id": issue.get("frame_id"), "validator": issue["validator"], "message": issue["message"]}
        for issue in detail["issues"]
        if issue["validator"] in PROMPT_REVIEW_VALIDATORS and issue["severity"] != "info"
        and (issue.get("frame_id") is None or issue["frame_id"] in shown)
    ]
    review: dict[str, Any] = {
        "id": contract_id,
        "title": report["title"],
        "frame_count": report["frame_count"],
        "frames_shown": report["frames_shown"],
        "filters": report["filters"],
        "counts": report["counts"],
        "status_labels": STATUS_LABELS,
        "runs": report["runs"],
        "todo": _todo(reviewed, prompt_issues, audit),
        "prompt_issues": prompt_issues,
        "audit": audit,
        "frames": [{key: value for key, value in item.items() if key != "_images"} for item in reviewed],
    }
    if sheets:
        target = out_dir or _default_review_dir(service, contract_id)
        review["out_dir"] = str(target)
        review["sheets"] = write_contact_sheets(target, review_title(detail), reviewed, per_frame=per_frame)
        target.mkdir(parents=True, exist_ok=True)
        (target / "review.json").write_text(json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8")
    return review


def review_contract(
    service: "ContractService",
    contract_id: str,
    *,
    frames: str | None = None,
    artist: str | None = None,
    current_only: bool = False,
    sheets: bool = False,
    out_dir: Path | None = None,
    per_frame: int = 8,
) -> dict[str, Any]:
    detail = service.detail(contract_id)
    report = results_report(
        service, contract_id, frames=frames, artist=artist, current_only=current_only, all_images=True, detail=detail,
    )
    reviewed = [
        _build_reviewed_entry(entry, _dedupe_images(_ordered_candidates(entry.pop("all_images"))), per_frame=per_frame)
        for entry in report["frames"]
    ]
    return _build_review_payload(
        service, contract_id, detail, report, reviewed, sheets=sheets, out_dir=out_dir, per_frame=per_frame,
    )


def _norm_image_key(path: str | Path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def _dedupe_images(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按规范化绝对路径去重，保留排在最前的一条（如复用清单指向同契约原图时只保留一条）。"""
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for image in images:
        key = _norm_image_key(image["path"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(image)
    return unique


def review_title(detail: dict[str, Any]) -> str:
    return detail["request"].get("title") or detail["id"]


def _default_review_dir(service: "ContractService", contract_id: str) -> Path:
    if service.output_dir is None:
        raise ValueError("没有配置出图目录，请用 --out 指定联系表目录")
    service.store.path_for(contract_id)  # 校验 id
    return service.output_dir / REVIEW_DIR / contract_id


def _ordered_candidates(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """代表图在前：已采用 > 当前提示词 > 其他；同类里新的在前（images 已按时间倒序）。"""
    def rank(image: dict[str, Any]) -> int:
        if image.get("picked"):
            return 0
        return 1 if not image.get("stale") else 2

    return sorted(images, key=rank)


def _is_adult(detail: dict[str, Any]) -> bool:
    for frame in detail["frames"]:
        text = "\n".join([frame["prompts"].get("positive") or ""] + [block["positive"] for block in frame.get("character_prompts") or []])
        if ADULT_HINTS & set(tag_keys(text)):
            return True
    return False


def _audit(reviewed: list[dict[str, Any]], frames: dict[str, dict[str, Any]], *, adult: bool) -> dict[str, Any]:
    warnings: dict[tuple[str, str], dict[str, Any]] = {}
    params: dict[tuple, dict[str, Any]] = {}
    unreadable = 0

    def warn(check: str, message: str, frame_id: str, path: str) -> None:
        item = warnings.setdefault((check, message), {"check": check, "message": message, "frames": [], "images": 0, "example": path})
        item["images"] += 1
        if frame_id not in item["frames"]:
            item["frames"].append(frame_id)

    for entry in reviewed:
        frame = frames[entry["id"]]
        positive = "\n".join([frame["submit"].get("positive") or ""] + [block["positive"] for block in frame.get("character_prompts") or []])
        positive_keys = set(tag_keys(positive))
        for image in entry["_images"]:
            try:
                info = read_image_parameters(image["path"])
            except (OSError, ValueError):
                unreadable += 1
                continue
            parameters = info.get("parameters") or {}
            core = info.get("png_text", {}).get("tags_machine_core")
            model = (core.get("model") if isinstance(core, dict) else None) or parameters.get("model_name") or info.get("png_text", {}).get("Source")
            width, height = parameters.get("width"), parameters.get("height")
            key = (image.get("artist") or "", model, parameters.get("steps"), parameters.get("scale"), parameters.get("cfg_rescale"),
                   parameters.get("sampler"), parameters.get("noise_schedule"))
            combo = params.setdefault(key, {"artist": key[0], "model": model, "steps": key[2], "scale": key[3], "cfg_rescale": key[4],
                                            "sampler": key[5], "noise_schedule": key[6], "sizes": Counter(), "images": 0})
            combo["images"] += 1
            if width and height:
                combo["sizes"][f"{width}x{height}"] += 1
            path = image["path"]
            orientation = _orientation(width, height)
            if frame.get("size") and orientation and orientation != frame["size"]:
                warn("size", f"画幅是 {orientation}，帧要求 {frame['size']}", entry["id"], path)
            uc = _negative_text(parameters)
            uc_keys = set(tag_keys(uc))
            if adult and "nsfw" in uc_keys:
                warn("negative", "契约是成人内容，但出图的负面词里有 nsfw（多半来自负面预设），会压制画面内容", entry["id"], path)
            clash = sorted((positive_keys & uc_keys) - {"nsfw"})
            if clash:
                warn("negative", "这些词同时在正向和负面里：" + ", ".join(clash[:6]), entry["id"], path)
            if frame.get("character_prompts") and _is_v4(model) and not _char_captions(parameters):
                warn("characters", "帧写了分角色块，但出图没有用 Character Prompts（被并进了主提示词）", entry["id"], path)

    by_artist: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for combo in params.values():
        by_artist[combo["artist"]].append(combo)
    notes = [
        {"check": "params", "message": f"画风 {name or '（未记录）'} 的出图参数不一致（{len(combos)} 种组合）", "frames": [], "images": sum(c["images"] for c in combos)}
        for name, combos in by_artist.items() if len(combos) > 1
    ]
    return {
        "params": [
            {**{k: v for k, v in combo.items() if k != "sizes"}, "sizes": dict(combo["sizes"].most_common())}
            for combo in sorted(params.values(), key=lambda item: -item["images"])
        ],
        "warnings": list(warnings.values()) + notes,
        "unreadable": unreadable,
        "adult": adult,
    }


def _orientation(width: Any, height: Any) -> str | None:
    if not width or not height:
        return None
    if width == height:
        return "square"
    return "portrait" if height > width else "landscape"


def _negative_text(parameters: dict[str, Any]) -> str:
    uc = parameters.get("uc") or parameters.get("negative_prompt")
    if isinstance(uc, str) and uc:
        return uc
    caption = ((parameters.get("v4_negative_prompt") or {}).get("caption") or {})
    return str(caption.get("base_caption") or "")


def _char_captions(parameters: dict[str, Any]) -> list[Any]:
    caption = ((parameters.get("v4_prompt") or {}).get("caption") or {})
    return [item for item in caption.get("char_captions") or [] if (item or {}).get("char_caption")]


def _is_v4(model: Any) -> bool:
    text = str(model or "").lower()
    return any(mark in text for mark in ("diffusion-4", "diffusion v4", "diffusion-5", "diffusion v5"))


def _todo(reviewed: list[dict[str, Any]], prompt_issues: list[dict[str, Any]], audit: dict[str, Any]) -> list[str]:
    todo: list[str] = []
    by_status: dict[str, list[str]] = defaultdict(list)
    for entry in reviewed:
        by_status[entry["status"]].append(entry["id"])
    if by_status.get("failed"):
        errors = Counter((entry.get("failure") or {}).get("error") or "未知错误" for entry in reviewed if entry["status"] == "failed")
        top = "；".join(f"{error}（{count} 帧）" for error, count in errors.most_common(2))
        todo.append(f"重出最近一次失败的帧：{_ids(by_status['failed'])}。错误：{top}")
    if by_status.get("missing"):
        todo.append(f"还没出图的帧：{_ids(by_status['missing'])}")
    if by_status.get("stale"):
        todo.append(f"只有旧提示词出的图，改过提示词后还没重出：{_ids(by_status['stale'])}")
    if by_status.get("pending"):
        todo.append(f"还在排队或生成中：{_ids(by_status['pending'])}")
    for issue in prompt_issues:
        todo.append(f"{issue['frame_id'] or '契约'}：{issue['message']}")
    for warning in audit["warnings"]:
        frames = f"（{_ids(warning['frames'])}）" if warning["frames"] else ""
        todo.append(f"出图参数：{warning['message']}{frames}")
    return todo


def _ids(ids: list[str], limit: int = 20) -> str:
    return ", ".join(ids[:limit]) + (f" 等 {len(ids)} 帧" if len(ids) > limit else "")


# ---------------------------------------------------------------------------
# 联系表
# ---------------------------------------------------------------------------

OVERVIEW_COLUMNS = 6
OVERVIEW_TILE = (220, 300)
OVERVIEW_ROWS_PER_SHEET = 6
DETAIL_TILE = (170, 230)
DETAIL_LABEL_WIDTH = 260
DETAIL_ROWS_PER_SHEET = 10
STATUS_COLORS = {"ok": (60, 160, 90), "stale": (150, 150, 150), "missing": (200, 70, 60), "failed": (200, 70, 60), "pending": (70, 120, 200)}
BACKGROUND = (24, 24, 28)
TEXT = (235, 235, 235)
MUTED = (160, 160, 170)
PICKED = (235, 185, 40)


def write_contact_sheets(out_dir: Path, title: str, reviewed: list[dict[str, Any]], *, per_frame: int = 8) -> list[str]:
    """overview_NN.jpg：每帧一张代表图按顺序排；frames_NN.jpg：每帧一行全部候选（已采用、当前提示词的在前）。"""
    from PIL import Image, ImageDraw

    out_dir.mkdir(parents=True, exist_ok=True)
    for old in list(out_dir.glob("overview_*.jpg")) + list(out_dir.glob("frames_*.jpg")):
        old.unlink()
    font, small, cjk = _fonts()
    label = (lambda text: text) if cjk else (lambda text: text.encode("ascii", "ignore").decode().strip())
    cache: dict[tuple[str, tuple[int, int]], Any] = {}

    def thumb(path: str, size: tuple[int, int]):
        key = (path, size)
        if key not in cache:
            try:
                with Image.open(path) as image:
                    image = image.convert("RGB")
                    image.thumbnail(size)
                    cache[key] = image.copy()
            except OSError:
                cache[key] = None
        return cache[key]

    written: list[str] = []
    header = 44

    # 总览
    per_sheet = OVERVIEW_COLUMNS * OVERVIEW_ROWS_PER_SHEET
    tile_w, tile_h = OVERVIEW_TILE
    caption = 38
    for sheet_index, start in enumerate(range(0, len(reviewed), per_sheet), start=1):
        chunk = reviewed[start:start + per_sheet]
        rows = (len(chunk) + OVERVIEW_COLUMNS - 1) // OVERVIEW_COLUMNS
        sheet = Image.new("RGB", (OVERVIEW_COLUMNS * (tile_w + 8) + 8, header + rows * (tile_h + caption + 8) + 8), BACKGROUND)
        draw = ImageDraw.Draw(sheet)
        draw.text((10, 10), label(f"{title} · 总览 {sheet_index}") or f"overview {sheet_index}", fill=TEXT, font=font)
        for offset, entry in enumerate(chunk):
            x = 8 + (offset % OVERVIEW_COLUMNS) * (tile_w + 8)
            y = header + (offset // OVERVIEW_COLUMNS) * (tile_h + caption + 8)
            _tile(draw, sheet, x, y, (tile_w, tile_h), entry, entry["_images"][0] if entry["_images"] else None, thumb, small, label)
            text = f"{entry['id']} {entry['title']}"
            draw.text((x, y + tile_h + 2), label(text)[:22], fill=TEXT, font=small)
            meta = f"{entry['images']} 张" + (f" · {entry['phase']}" if entry.get("phase") else "")
            draw.text((x, y + tile_h + 19), label(meta) or str(entry["images"]), fill=MUTED, font=small)
        path = out_dir / f"overview_{sheet_index:02d}.jpg"
        sheet.save(path, quality=85)
        written.append(str(path))

    # 每帧候选
    tile_w, tile_h = DETAIL_TILE
    for sheet_index, start in enumerate(range(0, len(reviewed), DETAIL_ROWS_PER_SHEET), start=1):
        chunk = reviewed[start:start + DETAIL_ROWS_PER_SHEET]
        columns = max(1, min(per_frame, max(len(entry["_images"]) for entry in chunk)))
        width = DETAIL_LABEL_WIDTH + columns * (tile_w + 6) + 8
        sheet = Image.new("RGB", (width, header + len(chunk) * (tile_h + 10) + 8), BACKGROUND)
        draw = ImageDraw.Draw(sheet)
        draw.text((10, 10), label(f"{title} · 候选 {sheet_index}") or f"frames {sheet_index}", fill=TEXT, font=font)
        for row, entry in enumerate(chunk):
            y = header + row * (tile_h + 10)
            color = STATUS_COLORS.get(entry["status"], MUTED)
            draw.rectangle((8, y, 12, y + tile_h), fill=color)
            lines = [
                f"{entry['id']} {entry['title']}",
                STATUS_LABELS.get(entry["status"], entry["status"]),
                f"{entry['images']} 张 · 当前 {entry['current']} · 采用 {entry['picked']}",
                entry.get("phase") or "",
                ((entry.get("failure") or {}).get("error") or "")[:60],
            ]
            for number, line in enumerate(line for line in lines if line):
                text = label(line)
                if text:
                    draw.text((20, y + 4 + number * 20), text[:26], fill=TEXT if number == 0 else MUTED, font=small)
            for column, image in enumerate(entry["_images"][:per_frame]):
                x = DETAIL_LABEL_WIDTH + column * (tile_w + 6)
                _tile(draw, sheet, x, y, (tile_w, tile_h), entry, image, thumb, small, label)
            if not entry["_images"]:
                draw.text((DETAIL_LABEL_WIDTH, y + tile_h // 2), label("无图") or "no image", fill=MUTED, font=small)
        path = out_dir / f"frames_{sheet_index:02d}.jpg"
        sheet.save(path, quality=85)
        written.append(str(path))
    return written


def _tile(draw, sheet, x: int, y: int, size: tuple[int, int], entry: dict[str, Any], image: dict[str, Any] | None, thumb, font, label) -> None:
    width, height = size
    draw.rectangle((x, y, x + width - 1, y + height - 1), fill=(40, 40, 46))
    if image is None:
        text = label(STATUS_LABELS.get(entry["status"], "")) or entry["status"]
        draw.text((x + 10, y + height // 2 - 8), text, fill=STATUS_COLORS.get(entry["status"], MUTED), font=font)
        return
    picture = thumb(image["path"], size)
    if picture is not None:
        sheet.paste(picture, (x + (width - picture.width) // 2, y + (height - picture.height) // 2))
    if image.get("picked"):
        draw.rectangle((x, y, x + width - 1, y + height - 1), outline=PICKED, width=4)
    if image.get("stale"):
        draw.rectangle((x, y, x + 44, y + 20), fill=(90, 90, 90))
        draw.text((x + 4, y + 2), label("旧") or "OLD", fill=TEXT, font=font)
    if image.get("seed") is not None:
        draw.rectangle((x, y + height - 20, x + width - 1, y + height - 1), fill=(0, 0, 0))
        draw.text((x + 4, y + height - 19), str(image["seed"]), fill=MUTED, font=font)


def _fonts():
    from PIL import ImageFont

    candidates = [
        "msyh.ttc", "msyh.ttf", "simhei.ttf", "simsun.ttc",
        "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", "/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/STHeiti Medium.ttc",
    ]
    for name in candidates:
        try:
            return ImageFont.truetype(name, 20), ImageFont.truetype(name, 15), True
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=20), ImageFont.load_default(size=15), False
    except TypeError:  # Pillow < 10.1
        default = ImageFont.load_default()
        return default, default, False


# ---------------------------------------------------------------------------
# pack-review
# ---------------------------------------------------------------------------

_SAFE_SCOPE_RE = re.compile(r"[^0-9A-Za-z._-]+")
_REPORT_ROUND_RE = re.compile(r"^(?P<kind>prompt|image)_r(?P<round>\d+)\.md$")


def _safe_scope(frames: str | None) -> str:
    if not frames:
        return "all"
    cleaned = _SAFE_SCOPE_RE.sub("_", frames.replace("，", ",").replace(",", "_")).strip("._-")
    return cleaned or "selected"


def _resolve_pack_paths(
    service: "ContractService",
    contract_id: str,
    *,
    kind: Literal["prompt", "image"],
    frames: str | None,
    out: Path | None,
) -> tuple[Path | None, Path, Path]:
    review_dir: Path | None = None
    if service.output_dir is not None:
        review_dir = _default_review_dir(service, contract_id)
    elif out is None:
        raise ValueError("没有配置出图目录，请用 --out 指定材料包输出路径")

    filename = f"{kind}_{_safe_scope(frames)}.md"
    if out is not None:
        pack_path = out if out.suffix.lower() == ".md" else out / filename
    else:
        assert review_dir is not None
        pack_path = review_dir / "packs" / filename

    report_dir = (review_dir / "reports") if review_dir is not None else (pack_path.parent / "reports")
    return review_dir, pack_path, report_dir


def _scan_reports(report_dir: Path, kind: Literal["prompt", "image"]) -> tuple[list[str], Path]:
    existing: list[tuple[int, str]] = []
    if report_dir.is_dir():
        for path in sorted(report_dir.glob(f"{kind}_r*.md")):
            match = _REPORT_ROUND_RE.match(path.name)
            round_num = int(match.group("round")) if match else 0
            existing.append((round_num, str(path)))
    existing.sort(key=lambda item: (item[0], item[1]))
    next_round = (max(item[0] for item in existing) + 1) if existing else 1
    return [item[1] for item in existing], report_dir / f"{kind}_r{next_round}.md"


def _existing_sheets(directory: Path | None) -> list[str]:
    if directory is None or not directory.is_dir():
        return []
    overview = sorted(directory.glob("overview_*.jpg"))
    frames = sorted(directory.glob("frames_*.jpg"))
    return [str(path) for path in (*overview, *frames)]


def _split_image_tokens(text: str) -> list[str]:
    items: list[str] = []
    for raw_line in text.replace("，", ",").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for part in stripped.split(","):
            item = part.strip().strip('"').strip("'")
            if item:
                items.append(item)
    return items


def _extract_job_item_paths(items: list[Any]) -> list[str]:
    paths: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        for image in item.get("images") or []:
            if isinstance(image, dict) and image.get("path"):
                paths.append(str(image["path"]))
    return paths


def load_explicit_images(
    image_args: list[str] | None = None,
    images_file: Path | None = None,
) -> tuple[dict[str, list[str]], list[str]] | None:
    """解析 --image 与 --images-file，返回 (按帧指定映射, 待自动归帧路径列表) 或 None。"""
    mapped: dict[str, list[str]] = {}
    flat: list[str] = []

    if images_file is not None:
        raw = sys.stdin.read() if str(images_file) == "-" else images_file.read_text(encoding="utf-8")
        stripped = raw.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except ValueError as exc:
                raise ValueError(f"--images-file JSON 解析失败：{exc}") from exc
            if isinstance(parsed, dict):
                if isinstance((parsed.get("result") or {}).get("items"), list):
                    flat.extend(_extract_job_item_paths(parsed["result"]["items"]))
                elif isinstance(parsed.get("items"), list):
                    flat.extend(_extract_job_item_paths(parsed["items"]))
                else:
                    for fid, paths in parsed.items():
                        if not isinstance(fid, str):
                            raise ValueError("--images-file JSON 映射的键必须是帧 id 字符串")
                        if isinstance(paths, str):
                            mapped.setdefault(fid, []).append(paths)
                        elif isinstance(paths, list) and all(isinstance(p, str) for p in paths):
                            mapped.setdefault(fid, []).extend(paths)
                        else:
                            raise ValueError(f"--images-file 中帧 {fid} 的值必须是字符串或路径列表")
            elif isinstance(parsed, list):
                for entry in parsed:
                    if isinstance(entry, str):
                        flat.append(entry)
                    elif isinstance(entry, dict) and entry.get("path"):
                        flat.append(str(entry["path"]))
                    else:
                        raise ValueError("--images-file JSON 列表元素必须是路径字符串或含 path 的对象")
            else:
                raise ValueError("--images-file JSON 必须是对象或列表")
        else:
            flat.extend(_split_image_tokens(raw))

    for arg in image_args or []:
        flat.extend(_split_image_tokens(arg))

    if not mapped and not flat:
        if images_file is not None or image_args:
            raise ValueError("指定的图片列表为空")
        return None
    return mapped, flat


def _image_record_from_path(
    service: "ContractService",
    contract_id: str,
    frame_id: str,
    path: Path,
    frame_prompt_hash: str | None,
    picks_for_frame: set[str],
    *,
    source_tag: str,
) -> dict[str, Any]:
    resolved = str(path.resolve())
    info = service._png_contract_info(path) or {}
    stat = path.stat()
    prompt_hash = info.get("prompt_hash")
    current = (frame_prompt_hash == prompt_hash) if prompt_hash else False
    record: dict[str, Any] = {
        "path": resolved,
        "run": path.parent.parent.name if path.parent.name == frame_id else path.parent.name,
        "frame_id": frame_id,
        "prompt_hash": prompt_hash,
        "artist": info.get("artist"),
        "seed": info.get("seed"),
        "created_at": stat.st_mtime,
        "current": current,
        "source_tag": source_tag,
    }
    if not current:
        record["stale"] = True
    if resolved in picks_for_frame:
        record["picked"] = True
    return record


def _resolve_explicit_images_by_frame(
    service: "ContractService",
    detail: dict[str, Any],
    all_results: dict[str, Any],
    explicit: list[str] | dict[str, list[str]] | tuple[dict[str, list[str]], list[str]],
) -> dict[str, list[dict[str, Any]]]:
    """校验显式图片路径存在并自动归帧，返回 {frame_id: [image_record, ...]}。"""
    if isinstance(explicit, dict):
        mapped, flat = explicit, []
    elif isinstance(explicit, tuple):
        mapped, flat = explicit
    else:
        mapped, flat = {}, explicit

    frame_map = {frame["id"]: frame for frame in detail["frames"]}
    frame_ids = set(frame_map)
    picks = all_results.get("picks") or {}

    by_path: dict[str, tuple[str, dict[str, Any]]] = {}
    for fid, imgs in (all_results.get("frames") or {}).items():
        for img in imgs:
            key = _norm_image_key(img["path"])
            if key not in by_path or (img.get("picked") and not by_path[key][1].get("picked")):
                by_path[key] = (fid, img)

    resolved_by_frame: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen_per_frame: dict[str, set[str]] = defaultdict(set)

    def add_image(target_fid: str | None, raw_path: str) -> None:
        path = Path(raw_path).expanduser()
        if not path.is_file():
            raise ValueError(f"图片不存在：{raw_path}")
        norm = _norm_image_key(path)
        known = by_path.get(norm)

        fid = target_fid
        if fid is not None and fid not in frame_ids:
            raise ValueError(f"契约中没有帧 {fid}")
        if fid is None and known is not None:
            fid = known[0]
        if fid is None and path.parent.name in frame_ids:
            fid = path.parent.name
        if fid is None:
            info = service._png_contract_info(path)
            if info and info.get("frame_id") in frame_ids:
                fid = str(info["frame_id"])
        if fid is None:
            raise ValueError(f"无法确定图片所属帧：{raw_path}")

        if norm in seen_per_frame[fid]:
            return
        seen_per_frame[fid].add(norm)

        if known is not None and known[0] == fid:
            record = {**known[1], "source_tag": "指定审片"}
            if not _is_current_image(record):
                record["stale"] = True
        else:
            record = _image_record_from_path(
                service,
                detail["id"],
                fid,
                path,
                frame_map[fid].get("prompt_hash"),
                {str(Path(p).resolve()) for p in picks.get(fid, [])},
                source_tag="指定审片",
            )
        resolved_by_frame[fid].append(record)

    for fid, paths in mapped.items():
        for p in paths:
            add_image(fid, p)
    for p in flat:
        add_image(None, p)
    return dict(resolved_by_frame)


def pack_review_materials(
    service: "ContractService",
    contract_id: str,
    *,
    kind: Literal["prompt", "image"] = "prompt",
    frames: str | None = None,
    context_frames: int = 1,
    artist: str | None = None,
    current_only: bool = False,
    include_stale: bool = False,
    run: str | None = None,
    all_rounds: bool = False,
    images: list[str] | dict[str, list[str]] | tuple[dict[str, list[str]], list[str]] | None = None,
    sheets: bool = False,
    per_frame: int = 8,
    prev_report: Path | None = None,
    out: Path | None = None,
) -> dict[str, Any]:
    """一键打包提示词复核 / 图片复核所需的 Markdown 派单材料。"""
    detail = service.detail(contract_id)
    if "parse_error" in detail:
        raise ValueError(detail["parse_error"])

    all_results: dict[str, Any] | None = None
    explicit_by_frame: dict[str, list[dict[str, Any]]] | None = None
    effective_frames = frames
    if kind == "image" and images is not None:
        all_results = service.results(contract_id, detail)
        explicit_by_frame = _resolve_explicit_images_by_frame(service, detail, all_results, images)
        if not explicit_by_frame:
            raise ValueError("指定的图片列表为空")
        if effective_frames is None:
            ordered_targets = [frame["id"] for frame in detail["frames"] if frame["id"] in explicit_by_frame]
            effective_frames = ",".join(ordered_targets)

    included_frames, target_ids, context_ids = select_frames_with_context(
        detail["frames"], effective_frames, context=max(0, context_frames)
    )
    target_set = set(target_ids)
    included_ids = [frame["id"] for frame in included_frames]
    included_set = set(included_ids)

    review_dir, pack_path, report_dir = _resolve_pack_paths(
        service, contract_id, kind=kind, frames=effective_frames, out=out
    )
    existing_reports, suggested_report_path = _scan_reports(report_dir, kind)

    image_review: dict[str, Any] | None = None
    candidates_meta: dict[str, list[dict[str, Any]]] = {}
    sheet_paths: list[str] = []
    if kind == "image":
        included_spec = ",".join(included_ids) if included_ids else None
        sheets_dir = pack_path.parent / f"{pack_path.stem}_sheets"
        effective_current_only = current_only or (not include_stale and explicit_by_frame is None)
        if explicit_by_frame is not None:
            report = results_report(
                service,
                contract_id,
                frames=included_spec,
                artist=artist,
                current_only=current_only,
                all_images=True,
                detail=detail,
            )
            reviewed: list[dict[str, Any]] = []
            for entry in report["frames"]:
                fid = entry["id"]
                all_frame_images = entry.pop("all_images")
                if fid in target_set:
                    chosen = list(explicit_by_frame.get(fid, []))
                elif fid in explicit_by_frame:
                    chosen = list(explicit_by_frame[fid])
                else:
                    ordered = _dedupe_images(_ordered_candidates(all_frame_images))
                    picked = [img for img in ordered if img.get("picked")]
                    chosen = [{**picked[0], "source_tag": "衔接代表图"}] if picked else []
                candidates_meta[fid] = chosen
                reviewed.append(_build_reviewed_entry(entry, chosen, per_frame=max(1, len(chosen))))
            effective_per_frame = max(1, per_frame, *(len(e["_images"]) for e in reviewed))
            image_review = _build_review_payload(
                service,
                contract_id,
                detail,
                report,
                reviewed,
                sheets=sheets,
                out_dir=sheets_dir if sheets else None,
                per_frame=effective_per_frame,
            )
            image_review["filters"]["explicit_images"] = True
        else:
            report = results_report(
                service,
                contract_id,
                frames=included_spec,
                artist=artist,
                current_only=effective_current_only,
                all_images=True,
                detail=detail,
            )
            reviewed = []
            for entry in report["frames"]:
                fid = entry["id"]
                ordered = _dedupe_images(_ordered_candidates(entry.pop("all_images")))
                if fid in target_set:
                    if run is not None:
                        ordered = [img for img in ordered if img.get("run") == run]
                    elif not all_rounds and not include_stale and ordered:
                        latest_run = max(ordered, key=lambda img: img.get("created_at", 0)).get("run")
                        if latest_run:
                            ordered = [img for img in ordered if img.get("run") == latest_run]
                    chosen = ordered[: max(1, per_frame)]
                else:
                    picked = [img for img in ordered if img.get("picked")]
                    chosen = [{**picked[0], "source_tag": "衔接代表图"}] if picked else []
                candidates_meta[fid] = chosen
                reviewed.append(_build_reviewed_entry(entry, chosen, per_frame=max(1, per_frame)))
            image_review = _build_review_payload(
                service,
                contract_id,
                detail,
                report,
                reviewed,
                sheets=sheets,
                out_dir=sheets_dir if sheets else None,
                per_frame=max(1, per_frame),
            )
            if run is not None:
                image_review["filters"]["run"] = run
            elif not all_rounds and not include_stale:
                image_review["filters"]["latest_run_only"] = True
        sheet_paths = list(image_review.get("sheets") or []) or _existing_sheets(sheets_dir) or _existing_sheets(review_dir)

    markdown = _render_pack_markdown(
        detail=detail,
        kind=kind,
        included_frames=included_frames,
        target_set=target_set,
        target_ids=target_ids,
        context_ids=context_ids,
        included_set=included_set,
        suggested_report_path=suggested_report_path,
        existing_reports=existing_reports,
        prev_report=prev_report,
        image_review=image_review,
        candidates_meta=candidates_meta,
        sheet_paths=sheet_paths,
    )
    pack_path.parent.mkdir(parents=True, exist_ok=True)
    pack_path.write_text(markdown, encoding="utf-8")

    result: dict[str, Any] = {
        "id": contract_id,
        "kind": kind,
        "pack_path": str(pack_path),
        "report_dir": str(report_dir),
        "suggested_report_path": str(suggested_report_path),
        "existing_reports": existing_reports,
        "target_frames": target_ids,
        "context_frames": context_ids,
        "included_frames": included_ids,
        "frame_count": len(included_frames),
    }
    if prev_report is not None:
        result["prev_report"] = str(prev_report)
    if kind == "image":
        result["explicit_images"] = explicit_by_frame is not None
        if explicit_by_frame is not None:
            result["specified_image_count"] = sum(len(v) for v in explicit_by_frame.values())
        if sheet_paths:
            result["sheets"] = sheet_paths
    return result


def _format_candidate_tags(meta: dict[str, Any] | None) -> str:
    if not meta:
        return ""
    tags: list[str] = []
    if meta.get("source_tag"):
        tags.append(str(meta["source_tag"]))
    tags.append("当前词版" if _is_current_image(meta) else "旧词版")
    if meta.get("picked"):
        tags.append("已采用")
    if meta.get("run"):
        tags.append(f"run={meta['run']}")
    return " [" + " | ".join(tags) + "]" if tags else ""


def _render_pack_markdown(
    *,
    detail: dict[str, Any],
    kind: Literal["prompt", "image"],
    included_frames: list[dict[str, Any]],
    target_set: set[str],
    target_ids: list[str],
    context_ids: list[str],
    included_set: set[str],
    suggested_report_path: Path,
    existing_reports: list[str],
    prev_report: Path | None,
    image_review: dict[str, Any] | None,
    candidates_meta: dict[str, list[dict[str, Any]]],
    sheet_paths: list[str],
) -> str:
    request = detail["request"]
    title = request.get("title") or detail["id"]
    kind_label = "提示词复核" if kind == "prompt" else "图片复核"
    lines: list[str] = [
        f"# 契约复核材料包（{kind_label}）",
        "",
        f"- 契约 id：{detail['id']}",
        f"- 标题：{title}",
        f"- 状态：{request.get('status')}",
        f"- 目标格式：{request.get('target_format')}",
        f"- 评审类型：{kind}",
        f"- 目标帧（{len(target_ids)}）：{', '.join(target_ids) if target_ids else '（无）'}",
        f"- 衔接上下文帧（{len(context_ids)}）：{', '.join(context_ids) if context_ids else '（无）'}",
        f"- 建议报告落盘路径：`{suggested_report_path}`",
    ]
    if prev_report is not None:
        lines.append(f"- 上一轮报告：`{prev_report}`")
    if existing_reports:
        lines.append("- 已有历史报告：" + "、".join(f"`{path}`" for path in existing_reports))

    guide_text = prompt_reviewer_guide() if kind == "prompt" else image_reviewer_guide()
    lines.extend(["", "## 复核执行指令", "", guide_text, ""])

    lines.extend(["## 用户原始要求与请求参数", *_request_lines(detail), ""])

    preamble = str(detail.get("preamble") or "").strip()
    lines.extend(["## 确认的计划区", preamble or "无", ""])

    counts = detail.get("issue_counts") or {}
    lines.extend(
        [
            "## 校验摘要（contract check）",
            f"- 计数：error={counts.get('error', 0)}, warn={counts.get('warn', 0)}, info={counts.get('info', 0)}",
        ]
    )
    relevant_issues = [
        issue
        for issue in (detail.get("issues") or [])
        if issue.get("severity") != "info" and (issue.get("frame_id") is None or issue.get("frame_id") in included_set)
    ]
    if relevant_issues:
        for issue in relevant_issues:
            fid = issue.get("frame_id") or "全局"
            lines.append(f"- [{issue.get('severity')}] {fid} ({issue.get('validator')}): {issue.get('message')}")
    else:
        lines.append("- 范围内无 error / warn")
    lines.append("")

    image_frames: dict[str, dict[str, Any]] = {}
    if kind == "image" and image_review is not None:
        image_frames = {entry["id"]: entry for entry in image_review.get("frames") or []}
        filters = image_review.get("filters") or {}
        img_counts = image_review.get("counts") or {}
        mode_note = "；mode=显式指定图片" if filters.get("explicit_images") else ""
        if filters.get("run"):
            mode_note += f"；run={filters['run']}"
        elif filters.get("latest_run_only"):
            mode_note += "；仅最新轮次(latest_run)"
        lines.extend(
            [
                "## 出图总览与审计",
                f"- 筛选条件：artist={filters.get('artist') or '全部'}；current_only={bool(filters.get('current_only'))}{mode_note}",
                "- 状态统计：" + "，".join(f"{k}={img_counts.get(k, 0)}" for k in STATUS_ORDER),
            ]
        )
        runs = image_review.get("runs") or []
        if runs:
            lines.append("- 轮次：" + "；".join(f"{r['run']}（{', '.join(r.get('artists') or []) or '-'}，{r['images']} 张）" for r in runs))
        if sheet_paths:
            lines.append("- 联系表：")
            for sp in sheet_paths:
                lines.append(f"  - `{sp}`")
        else:
            lines.append("- 联系表：尚未生成（可加 `--sheets` 生成）")
        todo = image_review.get("todo") or []
        if todo:
            lines.append("- 待办（todo）：")
            for item in todo:
                lines.append(f"  - {item}")
        audit = image_review.get("audit") or {}
        audit_warnings = audit.get("warnings") or []
        if audit_warnings:
            lines.append("- 元数据审计告警（audit.warnings）：")
            for w in audit_warnings:
                lines.append(f"  - [{w.get('check')}] {w.get('message')}（帧：{', '.join(w.get('frames') or [])}）")
        audit_params = audit.get("params") or []
        if audit_params:
            lines.append("- 实际生图参数（audit.params）：")
            for p in audit_params:
                lines.append(
                    f"  - artist={p.get('artist') or '-'} | model={p.get('model') or '-'} | "
                    f"size={p.get('size') or '-'} | steps={p.get('steps')} | cfg={p.get('cfg')} | sampler={p.get('sampler') or '-'}"
                )
        lines.append("")

    lines.append("## 帧内容与证据")
    lines.append("")
    for frame in included_frames:
        role_tag = "[本次复核目标]" if frame["id"] in target_set else "[衔接上下文]"
        tokens = frame.get("token_usage") or {}
        token_str = f"{tokens.get('tokens', '?')}/{tokens.get('limit', '?')}" if tokens else "-"
        lines.append(f"### {frame['id']} {frame.get('title') or ''} {role_tag}".strip())
        lines.append(
            f"- source: `{frame.get('source')}` | characters: {', '.join(frame.get('characters') or []) or '-'} | "
            f"size: {frame.get('size') or '-'} | prompt_hash: `{frame.get('prompt_hash')}` | tokens: {token_str}"
        )
        for key, text in (frame.get("prompts") or {}).items():
            lines.append(f"```{key}")
            lines.append(text)
            lines.append("```")
        notes = str(frame.get("notes") or "").strip()
        if notes:
            lines.append(f"备注：{notes}")
        if kind == "image":
            img_entry = image_frames.get(frame["id"]) or {}
            lines.append(f"- 出图状态：{img_entry.get('status') or 'missing'}")
            failure = img_entry.get("failure") or {}
            if failure:
                lines.append(f"- 最近失败：{failure.get('error')}（{failure.get('run')} / {failure.get('at')}）")
            if img_entry.get("representative"):
                lines.append(f"- 代表图：`{img_entry['representative']}`")
            meta_by_path = {_norm_image_key(m["path"]): m for m in candidates_meta.get(frame["id"], [])}
            candidates = img_entry.get("candidates") or []
            if candidates:
                lines.append("- 候选图：")
                for cand in candidates:
                    tag_str = _format_candidate_tags(meta_by_path.get(_norm_image_key(cand)))
                    lines.append(f"  - `{cand}`{tag_str}")
        lines.append("")

    lines.extend(
        [
            "---",
            "以上已包含本次复核所需的全部执行规范与材料，请严格按固定 4 节骨架输出报告。",
            "",
        ]
    )
    return "\n".join(lines)
