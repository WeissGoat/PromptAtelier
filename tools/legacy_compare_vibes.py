"""Resolve legacy Vibe arrays without adding their encodings to the gallery."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import unquote, urlsplit
import zlib

from tools import legacy_compare_audit as audit
from tools import legacy_compare_tasks as jobs

ROOTS = (Path("D:/AI/design/vibe"), Path(__file__).resolve().parents[2] / "design" / "vibe")
MATERIAL = "reference_image_multiple"


def image_path(uri):
    raw = unquote(urlsplit(uri).path)
    return Path(raw[1:] if raw[2:3] == ":" else raw)


def images(e, index):
    s = e["samples"][index]
    return s.get("images") or [s["prefix"] + f"_{slot}.png" for slot in e["slots"]]


def encoding_id(encoding):
    return sha256(encoding.encode("utf-8")).hexdigest()


def materials(path, expected):
    # The scan retained a digest of the complete ordered array, not individual assets.
    chunks = jobs.read_png_text_chunks_fast(path)
    values = json.loads(chunks.get("Comment") or "{}").get(MATERIAL)
    if not isinstance(values, list) or jobs.digest(values) != expected:
        return None
    return [encoding_id(v) for v in values]


def artwork(ids, roots):
    found = {}
    for root in roots:
        for file in sorted(root.rglob("*.naiv4vibe")):
            try:
                info = json.loads(file.read_bytes())
            except (OSError, ValueError):
                continue
            if not isinstance(info, dict):
                continue
            thumb = info.get("thumbnail") or ""
            if not re.fullmatch(r"data:image/(jpeg|png|webp);base64,[A-Za-z0-9+/=]+", thumb):
                thumb = ""
            for model in (info.get("encodings") or {}).values():
                for entry in model.values():
                    encoding = entry.get("encoding")
                    if not isinstance(encoding, str):
                        continue
                    key = encoding_id(encoding)
                    if key not in ids or (key in found and (found[key].get("thumb") or not thumb)):
                        continue
                    found[key] = dict(name=file.stem, thumb=thumb)
    return found


def array_hash(value):
    return value.get("sha256") if isinstance(value, dict) else None


def row_hashes(db, edits, urls, seed):
    changed = [params.get(MATERIAL) for _, params in edits]
    first = next((pair for pair in changed if pair), None)
    if first:
        base = array_hash(first[0])
    else:
        # Strength-only groups may span unrelated materials. Check each batch's base.
        record = db.execute("SELECT payload FROM samples WHERE path=? AND version=? AND error IS NULL",
                            (str(image_path(urls[0])), jobs.VERSION)).fetchone()
        if not record:
            raise ValueError(f"Missing cached Vibe metadata: {urls[0]}")
        params = json.loads(zlib.decompress(record[0]))["parameters"]
        if int(params["seed"]) != seed:
            raise ValueError(f"Vibe seed mismatch: {urls[0]}")
        base = array_hash(params.get(MATERIAL))
    return [base] + [array_hash(pair[1]) if pair else base for pair in changed]


def build(experiments, out, roots=ROOTS):
    groups = {}
    result = dict(groups=groups, assets={})
    selection = [e for e in experiments if "Vibe" in e["types"]]
    if not selection:
        return result
    cache = out / "vibe_arrays.json"
    arrays = json.loads(cache.read_text("utf-8")) if cache.exists() else {}
    database = (out / "task_samples.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database, uri=True)) as db:
        for e in selection:
            group = groups[e["id"]] = {}
            for i, sample in enumerate(e["samples"]):
                urls = images(e, i)
                hashes = row_hashes(db, e["edits"][sample["diff"]], urls, sample["seed"])
                for key, url in zip(hashes, urls):
                    if key and key not in arrays:
                        try:
                            ids = materials(image_path(url), key)
                        except (OSError, ValueError):
                            continue
                        if ids:
                            arrays[key] = ids
                            audit.write(cache, json.dumps(arrays))
                if not i:
                    group["base"] = hashes
                elif hashes != group["base"]:
                    group.setdefault("other", {})[str(i)] = hashes
    used = set()
    for group in groups.values():
        for hashes in [group["base"], *group.get("other", {}).values()]:
            for i, key in enumerate(hashes):
                hashes[i] = arrays.get(key) if key else []
                used.update(hashes[i] or [])
    result["assets"] = artwork(used, roots)
    return result
