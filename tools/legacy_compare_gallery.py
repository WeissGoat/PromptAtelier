"""Build a standalone, local-file preview of audited legacy Compare samples.

Run python -m tools.legacy_compare_gallery after tools.legacy_compare_audit.
Only the current image pair is opened by the browser. No web service is required.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from tools import legacy_compare_audit as audit
from tools import legacy_compare_tasks as jobs
from tools import legacy_compare_vibes as vibes


def sample_index(db):
    # The audit snapshot records the seed and folder, not the filename prefix.
    # Never guess a prefix or silently use a different cached seed.
    index = defaultdict(list)
    for path, size, modified in db.execute(
        "SELECT path,size,modified FROM samples WHERE version=? AND error IS NULL", (jobs.VERSION,)
    ):
        file = Path(path)
        match = jobs.IMAGE.fullmatch(file.name)
        if match and match["seed"].isdigit():
            index[file.parent, int(match["seed"]), int(match["slot"])].append(
                (match["prefix"].casefold(), file, size, modified))
    return index


def resolve(index, row, check_files):
    folder = Path(row["path"])
    files, prefixes = [], set()
    for slot in row["slots"]:
        choices = index.get((folder, row["seed"], slot), [])
        if len(choices) != 1:
            raise ValueError(f"{folder} seed {row['seed']} slot {slot}: {len(choices)} cached matches")
        prefix, file, size, modified = choices[0]
        if check_files:
            stat = file.stat()
            if (stat.st_size, stat.st_mtime_ns) != (size, modified):
                raise ValueError(f"File changed since audit: {file}")
        files.append(file)
        prefixes.add(prefix)
    if len(prefixes) != 1:
        raise ValueError(f"Mixed prefixes in {folder}")
    return jobs.Row(folder, row["seed"], tuple(files))


def retained_files(row, result):
    slots = jobs.kept_slots(result)
    files = dict(zip(result["slots"], row.files, strict=True))
    provenance = {}
    if slots != jobs.logical_slots(result):
        provenance["sourceSlots"] = slots
    if result.get("duplicates"):
        provenance["duplicates"] = result["duplicates"]
    return [files[slot].as_uri() for slot in slots], provenance


def build(out, check_files=False):
    snapshot = json.loads((out / "audit_samples.json").read_text("utf-8"))
    grouped = defaultdict(list)
    for group in snapshot["groups"]:
        if audit.candidate(group):
            for signature, part in audit.candidate_parts(group):
                grouped[signature].append(part)

    experiments = []
    database = (out / "task_samples.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database, uri=True)) as db:
        index = sample_index(db)
        for signature, groups in grouped.items():
            first = groups[0]["rows"][0]
            samples, edits = [], {}
            model = None
            for group in groups:
                for row in group["rows"]:
                    files = resolve(index, row, check_files)
                    actual = jobs.inspect_row(db, files, row["slots"], full=True)
                    if (actual.get("content") != signature or actual.get("strict") != row["strict"]
                            or actual["characters"] != row["characters"]):
                        raise ValueError(f"Audit and cache disagree: {files.folder}. Re-run legacy_compare_audit.")
                    # Rows with the same content can have different insertion offsets.
                    variant = row["strict"]
                    model = actual["model"]
                    edits.setdefault(variant, actual["edits"])
                    urls, provenance = retained_files(files, actual)
                    samples.append(dict(folder=files.folder.name, day=files.folder.parent.name,
                                        seed=row["seed"], character="、".join(row["characters"]),
                                        strengths=actual.get("strengths"),
                                        images=urls, diff=variant, **provenance))
            samples.sort(key=lambda r: (r["day"], r["folder"].rsplit("_", 1)[-1], r["seed"]), reverse=True)
            experiments.append(dict(id=signature, artist=first["artists"][0], slots=jobs.logical_slots(first),
                                    types=first["types"], model=model, samples=samples, edits=edits,
                                    tasks=len({g["task"] for g in groups}), groups=len(groups),
                                    batches=sum(g["size"] for g in groups)))
    experiments.sort(key=lambda e: (-len(e["samples"]), e["id"]))
    return experiments


def render(experiments, *, full=None, out=jobs.DEFAULT_OUT, snapshot=None):
    template = Path(__file__).with_suffix(".html").read_text("utf-8")
    template = template.replace("__FULL_SCAN__", json.dumps(full, ensure_ascii=False))
    summaries = {}
    report = out / "recipes.json"
    if full and (full.get("folded") or full.get("curated")) and (snapshot is not None or report.exists()):
        recipes = snapshot if snapshot is not None else json.loads(report.read_text("utf-8"))
        if recipes.get("gallery") == jobs.digest(experiments):
            cleanup = recipes.get("cleanup",{})
            for g in recipes["groups"]:
                summaries[g["id"]] = dict(title=g["title"], state=g["state"], passed=g["passed"],
                                          discard=cleanup.get("discarded",{}).get(g["id"]),
                                          previous=g["id"] in cleanup.get("previous",[]),
                                          source=g["columns"][g["source"]]["slot"],
                                          overrides={f"{c['batch']}/{c['slot']}":c["reason"]
                                                     for c in g.get("historyOverrides", [])},
                                          actions=[" · ".join(label for label,_ in col["description"])
                                                   for col in g["columns"]])
    template = template.replace("__RECIPES__", json.dumps(summaries, ensure_ascii=False).replace("<", "\\u003c"))
    catalog = json.dumps(vibes.build(experiments, out), ensure_ascii=False, separators=(",", ":"))
    template = template.replace("__VIBE_INDEX__", catalog.replace("<", "\\u003c"))
    payload = json.dumps(experiments, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return template.replace("__EXPERIMENT_DATA__", payload.replace("<", "\\u003c"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=jobs.DEFAULT_OUT)
    parser.add_argument("--check-files", action="store_true", help="Check sizes and timestamps against both archives")
    args = parser.parse_args()
    out = args.out.resolve()
    with closing(sqlite3.connect(out / "scan.lock", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        experiments = build(out, args.check_files)
        target = out / ("gallery_sample.html" if (out / "full.json").exists() else "gallery.html")
        audit.write(target, render(experiments, out=out))
        print(target, len(experiments), "experiments",
              sum(len(e["samples"]) for e in experiments), "samples")


if __name__ == "__main__":
    main()
