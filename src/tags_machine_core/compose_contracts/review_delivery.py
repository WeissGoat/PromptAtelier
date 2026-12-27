"""Validate review evidence and publish an immutable, byte-for-byte submission."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from tags_machine_core.file_lock import file_lock

from .selection import FRAME_SUFFIX_PATTERN

_VERDICTS = ("结构成立", "轻微异常", "视觉缺陷-重要", "视觉硬伤-阻断")
_HEADING = re.compile(r"^##\s+(?:[1-4一二三四][.、)）\s]*)?(.+)$", re.M)
_LABELS = (r"元数据", r"缺陷总表", r"逐项核验|逐帧", r"核验轨迹")
_ITEM_ID = rf"f[0-9]+{FRAME_SUFFIX_PATTERN}(?:#\d+)?"
_ITEM = re.compile(
    rf"^\s*(?:[-*+]\s*|\|\s*)?`?({_ITEM_ID})`?\s*(?:[|：:]|\s)\s*(.+)$", re.IGNORECASE,
)
_STUB = re.compile(r"^(?:正常|暂无|无|通过|待补|待填写|未检查|ok|todo|\.{2,}|[-—]+)[。！.! ]*$", re.I)


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _read(path: Path) -> dict:
    data = json.loads(path.read_bytes().decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"无效的复核清单 {path}")
    return data


def _create(path: Path, raw: bytes) -> None:
    """Publish without replacing a concurrently written report, including pre-migration files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        tmp = path.with_name(f".{uuid4().hex}.tmp")
        try:
            tmp.write_bytes(raw)
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
        finally:
            tmp.unlink(missing_ok=True)
    if path.is_symlink() or path.read_bytes() != raw:
        raise ValueError(f"已有不同内容或文件被改写，原件保留，拒绝覆盖 {path}")


def _manifest(pack: Path) -> Path:
    return pack.parent / ".gates" / (pack.stem + ".review.json")


def seal(pack: Path, body: str, *, contract_id: str, report: Path, frames: list[str], kind: str,
         candidates: list[dict], context: Path | None = None, blind: dict | None = None) -> str:
    """Bind the instructions to the exact dispatch. Only call after blind unlock for two-step packs."""
    pack = pack.resolve()
    document = context.resolve() if context else pack
    spec = dict(contract_id=contract_id, kind=kind, frames=frames, candidates=candidates,
                report=str(report.resolve()), pack=str(pack), document=str(document), body=_hash(body.encode()))
    if blind:
        locked = Path(blind["blind_locked_path"]).resolve()
        spec.update(locked=str(locked), locked_hash=_hash(locked.read_bytes()), blind_sha256=blind["blind_sha256"])
    ident = _hash(_json(spec))[:24]
    footer = (
        f"\n\n## 提交原始报告\n\n本包 review_id 为 {ident}。元数据须含契约 ID 和此编号。"
        "按四节规范写原文。第三节对每项单列一行，第四节至少两条有帧号和具体核验过程的记录。"
        "请把全文写入独立 UTF-8 草稿，执行下列命令。通过后返回回执和路径，不要自行改写正式报告。\n\n"
        f'~~~bash\nuv run tm-core contract submit-review "{pack}" --report-file "<草稿路径>"\n~~~\n'
    )
    document.write_text(body + footer, encoding="utf-8")
    _create(_manifest(pack), _json(dict(spec=spec, review_id=ident,
                                       pack_hash=_hash(pack.read_bytes()), document_hash=_hash(document.read_bytes()))))
    return ident


def _load(pack: Path) -> tuple[dict, Path, str]:
    sidecar = _manifest(pack)
    if not sidecar.is_file():
        raise ValueError("没有可提交的复核清单。两步审图先 unlock-review，旧版材料包请核对后重新打包。")
    m = _read(sidecar)
    spec = m["spec"]
    ident = _hash(_json(spec))[:24]
    document = Path(spec["document"])
    report = Path(spec["report"])
    if (m["review_id"] != ident or spec["pack"] != str(pack) or document.parent != pack.parent
            or report.parent.name != "reports" or not re.fullmatch(r"(?:image|prompt)_r\d+\.md", report.name)
            or report.name.split("_")[0] != spec["kind"]):
        raise ValueError("复核包、报告目标或版本不一致")
    if (_hash(pack.read_bytes()) != m["pack_hash"] or _hash(document.read_bytes()) != m["document_hash"]
            or f"review_id 为 {ident}" not in document.read_text(encoding="utf-8")):
        raise ValueError("材料包内容已变化，请核查派单版本")
    if "locked" in spec:
        gate = _read(pack.parent / ".gates" / (pack.stem + ".gate.json"))
        if (gate.get("review_id") != ident or gate.get("blind_sha256") != spec["blind_sha256"]
                or gate.get("blind_locked_path") != spec["locked"] or not gate.get("unlocked_at")):
            raise ValueError("门控回执与锁定记录不匹配")
        locked = Path(spec["locked"])
        if _hash(locked.read_bytes()) != spec["locked_hash"]:
            raise ValueError("已锁定的盲看记录被修改")
        text = locked.read_text(encoding="utf-8").partition("\n---\n")[2].strip()
        if "sha256:" + _hash(text.encode())[:16] != spec["blind_sha256"]:
            raise ValueError("盲看指纹不一致")
        spec["blind_text"] = text
    return spec, report, ident


def _sections(text: str) -> list[str]:
    headers = list(_HEADING.finditer(text))
    if len(headers) != 4 or not all(re.search(pattern, h[1]) for pattern, h in zip(_LABELS, headers)):
        raise ValueError("需要顺序正确的四个 ## 章节（元数据、缺陷总表、逐项核验、核验轨迹）")
    parts = [text[h.end():end].strip() for h, end in zip(headers, [m.start() for m in headers[1:]] + [len(text)])]
    if any(not p for p in parts):
        raise ValueError("报告存在空章节")
    return parts


def _contains(text: str, token: str) -> bool:
    return bool(re.search(r"(?<![a-z0-9_])" + re.escape(token) + r"(?![a-z0-9_])", text, re.I))


def _severity(text: str) -> int:
    return max((i for i, word in enumerate(_VERDICTS) if word in text), default=-1)


def _blind_findings(spec: dict) -> dict[str, int]:
    """Require explicit mappings for serious findings. Never infer an acquittal from missing data."""
    text = spec.get("blind_text", "")
    if not text:
        return {}
    ids = [c["candidate_id"] for c in spec["candidates"]]
    findings = {}
    current = None
    for line in text.splitlines():
        names = [cid for cid in ids if _contains(line, cid)]
        if names:
            current = names[0] if len(names) == 1 else None
        severity = _severity(line)
        if severity >= 2:
            if not current:
                raise ValueError("无法将已锁定的严重缺陷对应到具体候选，请核查盲看记录")
            findings[current] = max(findings.get(current, 0), severity)
    return findings


def _check_rows(spec: dict, coverage: str, defects: str) -> None:
    expected = {c["candidate_id"] for c in spec["candidates"]}
    missing_images = set(spec["frames"]) - {c["frame_id"] for c in spec["candidates"]}
    expected.update(missing_images)
    rows = {}
    for line in coverage.splitlines():
        match = _ITEM.match(line)
        if not match:
            continue
        name, evidence = match[1].lower(), match[2].strip(" |")
        if name in rows or name not in expected:
            raise ValueError(f"重复或不属于本包的核验条目 {name}")
        words = evidence
        for tag in _VERDICTS:
            words = words.replace(tag, "")
        words = words.strip(" |，。:：")
        if not words or _STUB.fullmatch(words):
            raise ValueError(f"{name} 缺少核验事实")
        if "#" in name and len({word for word in _VERDICTS if word in evidence}) != 1:
            raise ValueError(f"{name} 需给出唯一的阶段二判定标签")
        if spec["kind"] == "image" and name in missing_images and "缺图" not in evidence:
            raise ValueError(f"{name} 未标明缺图")
        rows[name] = evidence
    if absent := expected - rows.keys():
        raise ValueError("缺少逐项核验 " + "、".join(sorted(absent)))
    for name, level in _blind_findings(spec).items():
        label = "阻断" if level == 3 else "重要"
        if _severity(rows[name]) < level or not any(
            _contains(line, name) and (label in line or "阻断" in line) for line in defects.splitlines()
        ):
            raise ValueError(f"{name} 遗漏或降低了盲看{label}项")


def _check(spec, ident, raw):
    meta, defects, coverage, trail = _sections(raw.decode("utf-8-sig"))
    for key in [spec["contract_id"], ident, spec.get("blind_sha256")]:
        if key and not _contains(meta, key):
            raise ValueError(f"元数据缺少本包标识 {key}")
    if spec.get("locked") and spec["locked"].replace("\\", "/") not in meta.replace("\\", "/"):
        raise ValueError("元数据缺少已锁定盲看快照路径")
    _check_rows(spec, coverage, defects)
    observations = set()
    for line in trail.splitlines():
        if any(_contains(line, fid) for fid in spec["frames"]):
            evidence = re.sub(rf"{_ITEM_ID}|[\s\W\d_]", "", line, flags=re.IGNORECASE)
            if len(evidence) >= 8 and len(set(evidence)) >= 5:
                observations.add(evidence)
    if len(observations) < 2:
        raise ValueError("至少提供两条不同的核验轨迹，每行写目标帧号、对照部位和实际证据")


def _inspect(pack: Path, draft: bytes | None, *, publish: bool) -> dict:
    pack = pack.resolve()
    spec, report, ident = _load(pack)
    raw = draft if draft is not None else report.read_bytes()
    _check(spec, ident, raw)
    archive = report.parent / ".submitted" / report.stem
    original = archive / "original.md"
    receipt = archive / "receipt.json"
    info = dict(review_id=ident, contract_id=spec["contract_id"], kind=spec["kind"], target_frames=spec["frames"],
                pack_path=str(pack), report_path=str(report), report_sha256=_hash(raw),
                original_path=str(original), candidate_count=len(spec["candidates"]))
    if publish:
        # Never overwrite existing history. If interrupted, the same bytes can finish publication.
        if report.exists() and report.read_bytes() != raw:
            raise ValueError("已有不同内容的报告，拒绝覆盖")
        reused = receipt.is_file()
        _create(original, raw)
        _create(report, raw)
        _create(receipt, _json(info))
        return dict(info, status="submitted", reused=reused)
    if draft is None:
        if not receipt.is_file() or not original.is_file() or _read(receipt) != info or original.read_bytes() != raw:
            raise ValueError("正式报告与原始提交或回执不一致")
        return dict(info, status="verified")
    return dict(info, status="draft_valid")


def submit(pack: Path, data: bytes) -> dict:
    with file_lock(_manifest(pack.resolve()).with_suffix(".lock"), timeout=15):
        return _inspect(pack, data, publish=True)


def validate(pack: Path, draft: bytes | None = None) -> dict:
    return _inspect(pack, draft, publish=False)
