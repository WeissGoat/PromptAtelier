"""Rehearse the one-time legacy migration. Never writes to the live Compare Studio store."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import shutil
import tempfile
import time

from tools import legacy_compare_studio_files as files
from tools import legacy_compare_recipes as rec

v2, studio, sp, jobs = rec.v2, rec.studio, files.sp, files.sp.jobs
VERSION = 1


def inputs(out):
    token, groups, rows = files.manifest(out)
    proof = sp.read(out / "web_plan_evidence.json")
    if (files.checksum(out / "final_ready.json") != proof["digest"]["ready"] or
            files.checksum(out / "final_batches.jsonl") != proof["digest"]["batches"]):
        raise ValueError("Re-evaluate the proposed aliases for this manifest")
    primary, alias = proof["alias"]
    a, b = groups[primary], groups[alias]
    if (a["plan"] != b["plan"] or a["artist"] != b["artist"] or a["source"] != b["source"] or
            studio.normalize_novelai_model(a["model"], default="") != studio.normalize_novelai_model(b["model"], default="") or
            not studio.normalize_novelai_model(a["model"], default="")):
        raise ValueError("Incompatible model labels")
    a["aliases"] = [alias]
    a["count"] += b["count"]
    rows[primary].extend(rows.pop(alias))
    del groups[alias]
    positions = {}
    for prefix, bucket in (("q", "quality"), ("r", "remaining")):
        plan = sp.read(out / bucket / "plan.json")
        for batch in rows.values():
            for row in batch:
                ref = row["ref"]
                if ref[0] == prefix:
                    _, _, folder, seed, names = plan["rows"][int(ref[1:])]
                    originals = [(Path(folder) / name).as_uri() for name in names]
                    positions[ref] = [originals.index(u) for u in row["images"]]
                    if seed != row["seed"]:
                        raise ValueError("Mismatched seed")
    for batch in rows.values():
        for row in batch:
            row["pos"] = positions.get(row["ref"])
    return token, groups, rows


def initialize(out, root):
    global store, assets
    sp.start(out)
    store = v2.CompareV2Store(root=root)
    assets = root / "history_vibes"


def load(row):
    x = dict(s=row["seed"], urls=row["images"], pos=row["pos"])
    return sp.load(row["ref"], x)


def identity(row):
    # The original column order and the snapshot row index can both change.
    return "lc_" + jobs.digest([row["seed"], sorted(u.casefold() for u in row["images"])])


def make_experiment(group, rows):
    k = group["id"]
    plan = sp.trial.small.plans(group, assets)
    base = group["source"]
    order = [base] + [i for i in range(len(plan)) if i != base]
    variants = []
    for rank, j in enumerate(order):
        variant = dict(plan[j], order=rank, role="baseline" if rank == 0 else "variant", visible=True)
        variant.setdefault("name", f"基准 · {variant['id']} 号" if rank == 0 else f"{variant['id']} 号")
        variants.append(variant)
    cases, cells = [], {}
    for row in rows:
        imgs = load(row)
        tpl, _, extra = imgs[base]
        paths = [files.image_path(u) for u in row["images"]]
        tpl = v2.sanitize_template_for_storage(tpl)
        tpl["sourceImage"] = dict(filename=paths[base].name, sourcePath=str(paths[base]))
        cid = identity(row)
        if cid in cells:
            raise ValueError("Repeated source batch")
        case = dict(id=cid, name=f"{paths[base].parent.name} · {row['seed']}", template=tpl,
                    artist=group["artist"], character=extra.get("character"), action=extra.get("action"),
                    origin=dict(catalogue="legacy", group=row["experiment"], ref=row["ref"]))
        cases.append(case)
        cells[cid] = {}
        for j, var in enumerate(plan):
            cell = dict(status="succeeded", resultImage=dict(path=str(paths[j]), seed=row["seed"]))
            if int(var["id"]) in row.get("corrections", []):
                cell["cellOverride"] = dict(prompt=imgs[j][0]["prompt"])
            cells[cid][var["id"]] = cell
    return dict(id="legacy_" + k, artistId="artist_" + jobs.digest(group["artist"].casefold())[:20],
                name=group["title"], description="历史对比", storage="sqlite", variants=variants,
                legacySources=[k, *group.get("aliases", [])], createdAt=v2._now_iso(),
                activeJobId=None, cases=cases, cells=cells)


def build(task):
    group, rows, stamp = task
    k = group["id"]
    exp = make_experiment(group, rows)
    store._save_experiment_unlocked(exp, update_index=False)
    db = store._rows(exp["id"])
    with db.connection() as conn:
        _, summary = db.meta(conn)
    summary["stamp"] = stamp
    sp.write(store.root / "built" / (k + ".json"), jobs.canonical(summary))
    return len(rows)


def replay_row(exp, case, row, group, *, live=False):
    images = load(row)
    cid = case["id"]
    if identity(row) != cid:
        raise ValueError("Incorrect stored case order")
    src = group["source"]
    paths = [files.image_path(u) for u in row["images"]]
    if case["template"]["sourceImage"]["sourcePath"] != str(paths[src]):
        raise ValueError("Incorrect source path")
    columns = {v["id"]: j for j, v in enumerate(group["plan"])}
    if len(exp["variants"]) != len(columns) or columns[exp["variants"][0]["id"]] != src:
        raise ValueError("Wrong stored columns")
    def cached(path):
        if path != paths[src]:
            raise ValueError("Incorrect source for embedded references")
        return {"parameters": images[src][1]}
    for var in exp["variants"]:
        j = columns[var["id"]]
        cell = exp["cells"][cid][var["id"]]
        if (cell["status"] != "succeeded" or cell["resultImage"]["path"] != str(paths[j])
                or cell["isNoOp"] or cell["resultImage"]["seed"] != row["seed"]):
            raise ValueError(f"Invalid saved cell {j}")
        prepared = store._build_render_prepared(exp=exp, case=case, variant=var, cell=cell, output_dir="")
        request = studio.RenderRequest.model_validate(prepared["render_request"])
        resolved = studio._hydrate_reference_images(request, source_reader=None if live else cached)
        actual = studio.payload(resolved)
        wanted = studio.expected(images[j])
        if actual != wanted:
            bad = [k for k in ("model", "input") if actual[k] != wanted[k]]
            p, q = actual["parameters"], wanted["parameters"]
            bad += [k for k in p.keys() | q.keys() if p.get(k) != q.get(k)]
            raise ValueError(f"Column {j} differs in {sorted(bad)}")


def replay(task):
    group, batch, start, path, live = task
    k = group["id"]
    failures = {}
    for n in range(0, len(batch), 50):
        subset = batch[n:n+50]
        page = store.get_experiment("legacy_" + k, offset=start + n, limit=len(subset))
        if page["page"]["total"] != group["count"]:
            raise ValueError("Wrong stored group size")
        for case, row in zip(page["cases"], subset, strict=True):
            try:
                replay_row(page, case, row, group, live=live)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                failures[row["ref"]] = str(exc)[:160]
    sp.write(path, jobs.canonical(dict(group=k, count=len(batch), failures=failures)))
    return len(batch)

def run(out, workers, *, live=False, sample=False):
    token, groups, rows = inputs(out)
    stamp = jobs.digest([VERSION, token, rec.VERSION, list(groups)])
    root = Path(tempfile.gettempdir()).resolve() / ("compare-rehearsal-" + stamp[:16])
    if root == v2.COMPARE_V2_ROOT.resolve() or (root / "index.json").exists() and not (root / "rehearsal").exists():
        raise ValueError("Use an isolated rehearsal directory")
    for directory in ("experiments", "history_vibes", "built", "checks", "samples", "live"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    (root / "rehearsal").write_text(stamp, encoding="utf8")
    names = sp.archive.check_assets(out, groups.values())
    for name in names:
        dest = root / "history_vibes" / name
        if not dest.exists() or files.checksum(dest) != Path(name).stem:
            shutil.copyfile(out / "recipe_assets" / name, dest)
    ordered = sorted(groups, key=lambda k: -groups[k]["count"])
    print(root, len(groups), "groups", len(names), "assets", flush=True)
    t = time.monotonic()
    def tasks(pool, func, jobs_to_run):
        print(func.__name__, len(jobs_to_run), "pending", flush=True)
        submitted = [pool.submit(func, job) for job in jobs_to_run]
        count = 0
        for n, f in enumerate(as_completed(submitted), 1):
            count += f.result()
            if n % 60 == 0 or n == len(submitted):
                print(func.__name__, n, "/", len(submitted), count, "rows", round(time.monotonic()-t, 1), "s", flush=True)
    with ProcessPoolExecutor(max_workers=workers, initializer=initialize, initargs=(out, root)) as pool:
        todo = []
        for k in ordered:
            mark = root / "built" / (k+".json")
            if not (mark.exists() and sp.read(mark)["stamp"] == stamp and (root/"experiments"/("legacy_"+k+".sqlite3")).is_file()):
                todo.append((groups[k], rows[k], stamp))
        tasks(pool, build, todo)
        summaries = [sp.read(root / "built" / (k+".json")) for k in ordered]
        artists = {s["artistId"]:groups[k]["artist"] for k,s in zip(ordered,summaries,strict=True)}
        index = v2.CompareV2Store(root)._default_index()
        index.update(artists=[dict(id=k,name=v) for k,v in artists.items()], experiments=summaries)
        sp.write(root / "index.json", jobs.canonical(index))
        print("Stored", sum(s["caseCount"] for s in summaries), "pending cells", sum(s["pendingCount"] for s in summaries), flush=True)
        todo, checks = [], []
        directory = "samples" if sample else "live" if live else "checks"
        for k in ordered:
            group = groups[k]
            for start in range(0, len(rows[k]), 250):
                path = root / directory / f"{k}.{start}.json"
                checks.append(path)
                if not path.exists() or sp.read(path)["failures"]:
                    chunk = rows[k][start:start+(1 if sample else 250)]
                    todo.append((group, chunk, start, path, live or sample))
                if sample:
                    break
        tasks(pool, replay, todo)
    results = [sp.read(path) for path in checks]
    checks_failed = {i:reason for r in results for i,reason in r["failures"].items()}
    bad = {r["group"] for r in results if r["failures"]}
    for k,s in zip(ordered,summaries,strict=True):
        cells = len(groups[k]["plan"]) * len(rows[k])
        if (s["caseCount"] != len(rows[k]) or s["runnableCount"] != cells or s["pendingCount"]
                or s["succeededCount"] != cells):
            bad.add(k)
    checked = sum(r["count"] for r in results)
    assert checked == (len(groups) if sample else sum(map(len,rows.values())))
    report = dict(stamp=stamp, token=token, root=str(root), checked=checked, groups=len(groups), errors=checks_failed,
                  assets=len(names), blocked=sorted(bad), cells=sum(s["succeededCount"] for s in summaries))
    print("Checked", checked, "rows", len(bad), "blocked groups", Counter(checks_failed.values()).most_common(5))
    sp.write(out / "studio_check" / (directory + ".json"), jobs.canonical(report))
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=jobs.DEFAULT_OUT)
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument("--sample", action="store_true", help="Read one actual source image per experiment from disk")
    cli.add_argument("--live-files", action="store_true", help="Hydrate all sources from the original files")
    args = cli.parse_args()
    run(args.out.resolve(), args.workers, live=args.live_files, sample=args.sample)
