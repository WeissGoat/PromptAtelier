"""Read-only check of every member of the final main catalogue against the PNG metadata cache."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import stat
import time

from tools import legacy_compare_sparse as sp
from tools.legacy_compare_vibes import image_path


def checksum(path):
    result = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def manifest(out):
    ledger = sp.read(out / "final_ready.json")
    groups = {g["id"]: g for g in ledger["groups"]}
    inputs = out / ledger["index"]
    token = sp.jobs.digest([checksum(inputs), checksum(out / "final_ready.json")])
    rows = defaultdict(list)
    with inputs.open(encoding="utf8") as f:
        for line in f:
            row = json.loads(line)
            if row["experiment"] in groups:
                rows[row["experiment"]].append(row)
    count = sum(map(len, rows.values()))
    if len(groups) != len(ledger["groups"]) or count != ledger["batches"]:
        raise ValueError("Incorrect catalogue size")
    for k, g in groups.items():
        if not g["ready"] or [d["ref"] for d in rows[k]] != g["rows"] or len(rows[k]) != g["count"]:
            raise ValueError(f"Wrong catalogue membership in {k}")
        if any(len(d["images"]) != len(g["plan"]) for d in rows[k]):
            raise ValueError(f"Invalid number of cells in {k}")
    return token, groups, rows


def expected_files(out, rows):
    result = defaultdict(list)
    used = set()
    for prefix, folder in (("q", "quality"), ("r", "remaining"), ("s", "")):
        if folder:
            plan = sp.read(out / folder / "plan.json")
            with closing(sp.ro(out / folder / "metadata.sqlite3")) as db:
                if db.execute("select token from scope").fetchone() != (plan["token"],):
                    raise ValueError("Metadata plan mismatch")
                records = dict(db.execute("select id,stamp from batches where error is null"))
        else:
            with closing(sp.ro(out / "task_samples.sqlite3")) as db:
                samples = {p: (s, m) for p, s, m in db.execute(
                    "select path,size,modified from samples where version=? and error is null", (sp.jobs.VERSION,))}
        for k, group in rows.items():
            for row in group:
                ref = row["ref"]
                if ref[0] != prefix:
                    continue
                if ref in used:
                    raise ValueError(f"Repeated ref {ref}")
                used.add(ref)
                paths = [str(image_path(u)) for u in row["images"]]
                if folder:
                    n = int(ref[1:])
                    _, _, home, seed, names = plan["rows"][n]
                    if seed != row["seed"]:
                        raise ValueError(f"Seed changed at {ref}")
                    originals = [str(Path(home) / name) for name in names]
                    positions = [originals.index(p) for p in paths]
                    stamps = json.loads(records[n])
                    stamps = [stamps[i] for i in positions]
                else:
                    positions = []
                    stamps = [samples[p] for p in paths]
                result[paths[0][:2]].append((ref, k, paths, positions, stamps))
    if len(used) != sum(map(len, rows.values())):
        raise ValueError("Source files missing from inventory")
    return result


def check_chunk(dest, entries):
    errors, positions = {}, {}
    for ref, k, paths, pos, stamps in entries:
        if pos:
            positions[ref] = pos
        for j, (path, stamp) in enumerate(zip(paths, stamps, strict=True)):
            try:
                f = Path(path).stat()
                if (not stat.S_ISREG(f.st_mode) or not f.st_size or
                        (f.st_size, f.st_mtime_ns) != tuple(stamp)):
                    raise ValueError("原图大小或修改时间变化")
            except (OSError, ValueError) as e:
                errors.setdefault(ref, []).append([k, j, str(e)[:160]])
    sp.write(dest, sp.jobs.canonical(dict(errors=errors, positions=positions,
             rows=len(entries), images=sum(len(x[2]) for x in entries))))


def check(out, resume=False):
    token, _, rows = manifest(out)
    sources = expected_files(out, rows)
    dest = out / "studio_check" / token
    dest.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    files = []
    jobs = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for drive, batch in sorted(sources.items(), key=lambda item: -len(item[1])):
            batch.sort(key=lambda x: x[2][0])
            for j in range(0, len(batch), 512):
                file = dest / f"{drive[0]}_{j:06}.json"
                files.append(file)
                if not (resume and file.exists()):
                    jobs.append(pool.submit(check_chunk, file, batch[j:j+512]))
        print("Files to check", {k: len(v) for k,v in sources.items()}, len(jobs), "chunks")
        for j, f in enumerate(as_completed(jobs), 1):
            f.result()
            if j % 20 == 0:
                print(j, "/", len(jobs), round(time.monotonic() - started, 1), "s", flush=True)
    summary = dict(token=token, rows=0, images=0, positions={}, errors={})
    for file in files:
        part = sp.read(file)
        for field in ("images", "rows"):
            summary[field] += part[field]
        for field in ("positions", "errors"):
            summary[field].update(part[field])
    sp.write(out / "studio_check" / "files.json", sp.jobs.canonical(summary))
    print(summary["rows"], summary["images"], "failed", len(summary["errors"]),
          Counter(t[2][:32] for r in summary["errors"].values() for t in r).most_common(3))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=sp.jobs.DEFAULT_OUT)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    check(args.out.resolve(), args.resume)
