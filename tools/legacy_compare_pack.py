"""Build resumable, sequential inputs for the offline recipe check from the scan snapshot."""
from __future__ import annotations

import base64
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
import zlib

from tools import legacy_compare_review as review
from tools import legacy_compare_tasks as jobs
from tools.legacy_compare_vibes import image_path, images

HEAVY = ("reference_image", "reference_image_multiple", "director_reference_images", "image", "mask")


def snapshot(out):
    f = out / "task_samples.sqlite3"
    def stamp(path):
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        # SQLite may create an empty WAL just by opening a read-only connection.
        return [info.st_size, info.st_mtime_ns] if info.st_size else None
    return jobs.digest([jobs.VERSION, [stamp(f), stamp(f.with_suffix(".sqlite3-wal"))]])


def extract(url, key, digest, directory):
    dest = directory / (digest + ".json")
    if dest.exists():
        return
    path = image_path(url)
    params = json.loads(jobs.read_png_text_chunks_fast(path).get("Comment") or "{}")
    values = params.get(key)
    if jobs.digest(values) != digest:
        raise ValueError(f"Reference mismatch {path}")
    for data in values if isinstance(values, list) else [values]:
        if not base64.b64decode(data, validate=True):
            raise ValueError(f"Empty encoding in {path}")
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(jobs.canonical(values), "utf-8")
    tmp.replace(dest)


def token(e, snapshot_id):
    return jobs.digest([snapshot_id, e["slots"], e["samples"]])


def pack(out, data):
    directory = out / "recipe_cache"
    directory.mkdir(exist_ok=True)
    source = out / "task_samples.sqlite3"
    stamp = snapshot(out)
    start = time.monotonic()
    cached = set()
    n = 0
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("PRAGMA mmap_size=1800000000")
        for j, e in enumerate(data):
            target = directory / (token(e, stamp)+".pack")
            if target.exists():
                continue
            tmp = target.with_suffix(".tmp")
            with tmp.open("wb") as fp:
                buf = []
                for i, s in enumerate(e["samples"]):
                    row = []
                    for url in images(e, i):
                        entry = db.execute("SELECT payload FROM samples WHERE path=? AND version=? AND error IS NULL",
                                           (str(image_path(url)), jobs.VERSION)).fetchone()
                        if not entry:
                            raise ValueError(f"No scan record for {url}")
                        raw = zlib.decompress(entry[0])
                        meta = json.loads(raw)
                        p = meta["parameters"]
                        if int(p["seed"]) != s["seed"]:
                            raise ValueError(f"Seed mismatch {url}")
                        for key in HEAVY:
                            if isinstance(p.get(key), dict) and "sha256" in p[key]:
                                digest = p[key]["sha256"]
                                if digest not in cached:
                                    extract(url, key, digest, directory)
                                    cached.add(digest)
                        row.append(raw)
                    buf.append(b"[" + b",".join(row) + b"]")
                    n += 1
                    if len(buf) == 128 or i+1 == len(e["samples"]):
                        block = zlib.compress(b"[" + b",".join(buf) + b"]", 1)
                        fp.write(len(block).to_bytes(4, "big") + block)
                        buf.clear()
            tmp.replace(target)
            if j % 20 == 0 or e["batches"] > 1000:
                print(j+1, n, "batches", len(cached), "ref sets", round(time.monotonic()-start,1), flush=True)
    if snapshot(out) != stamp:
        raise ValueError("Metadata changed while packing")
    return stamp


def read_pack(path):
    with path.open("rb") as fp:
        while size := fp.read(4):
            yield from json.loads(zlib.decompress(fp.read(int.from_bytes(size,"big"))))


if __name__ == "__main__":
    out = jobs.DEFAULT_OUT
    print(pack(out, review.read_data(out/"gallery_folded.html")))
