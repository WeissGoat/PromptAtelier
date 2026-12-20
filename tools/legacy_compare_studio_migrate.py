"""One-off, resumable Compare Studio transfer. No inference, queue or generation endpoints.

Use backup, stage, publish (with the local server stopped), verify. Repeating a
published transfer is read-only. The preflight proof pins the original 48 experiments.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
from uuid import uuid4
import zlib

PROJECT = Path(__file__).resolve().parents[1]
OUTPUT = PROJECT / "output"
WEB = OUTPUT / "compare_v2"
CATALOG = OUTPUT / "legacy_compare_scan"
CHECK = CATALOG / "studio_check"
BACKUPS = OUTPUT / "compare_v2_backups"
VERSION = 1


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    with temp.open("xb") as stream:
        stream.write(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def inventory(folder):
    return {p.relative_to(folder).as_posix(): [p.stat().st_size, digest(p)]
            for p in sorted(folder.rglob("*")) if p.is_file()}


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def check_backup(folder):
    record = read(folder / "manifest.json")
    require(record["web"] == str(WEB) and record["files"] == inventory(folder / "compare_v2"),
            "Backup not verified")
    return record


def backup():
    source = read(WEB / "index.json")
    require(not any(e.get("activeJobId") for e in source["experiments"]), "Active job in workspace")
    require(not any(p.name.endswith(("-wal", "-journal")) for p in WEB.rglob("*")), "Open SQLite writer")
    require(not any(p.is_symlink() for p in WEB.rglob("*")), "Unexpected symlink")
    folder = BACKUPS / (datetime.now().strftime("%Y%m%d-%H%M%S") + "_before_legacy_672")
    folder.mkdir(parents=True, exist_ok=False)
    original = inventory(WEB)
    shutil.copytree(WEB, folder / "compare_v2", copy_function=shutil.copy2)
    require(original == inventory(WEB), "Workspace changed during backup")
    record = dict(time=now(), web=str(WEB), experiments=len(source["experiments"]),
                  cases=sum(e["caseCount"] for e in source["experiments"]), files=original)
    write(folder / "manifest.json", record)
    check_backup(folder)
    print(folder, len(original), "files", sum(v[0] for v in original.values()), "bytes", flush=True)
    return folder


@contextmanager
def exclusive():
    # OS releases this lock on termination, including interrupted staging.
    import msvcrt
    BACKUPS.mkdir(parents=True, exist_ok=True)
    with (BACKUPS / "legacy_672.lock").open("a+b") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def check_sources(folder, *, resume=False):
    """Recheck all file versions in this run, retaining independent completed chunks."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from tools import legacy_compare_studio_files as files

    check_backup(folder)
    token, _, batches = files.manifest(CATALOG)
    require(token == read(CHECK / "checks.json")["token"], "Preflight inputs changed")
    source = files.expected_files(CATALOG, batches)
    dest = folder / "source_checks" / token
    dest.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    print("Rechecking original files by drive", {d: len(rows) for d, rows in source.items()}, flush=True)
    paths = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = []
        for drive, rows in sorted(source.items(), key=lambda t: -len(t[1])):
            rows.sort(key=lambda t: t[2][0])
            for start in range(0, len(rows), 512):
                path = dest / f"{drive[0]}_{start:06}.json"
                paths.append(path)
                if resume and path.is_file() and not read(path)["errors"]:
                    continue
                jobs.append(pool.submit(files.check_chunk, path, rows[start:start+512]))
        for n, f in enumerate(as_completed(jobs), 1):
            f.result()
            if n % 30 == 0 or n == len(jobs):
                print("Source checks", n, "/", len(jobs), round(time.monotonic()-started, 1), "s", flush=True)
    result = dict(token=token, checked=now(), rows=0, images=0, errors={})
    for path in paths:
        item = read(path)
        result["rows"] += item["rows"]
        result["images"] += item["images"]
        result["errors"].update(item["errors"])
    write(folder / "files.json", result)
    require(not result["errors"], f'{len(result["errors"])} changed batches, see files.json')
    print(result["rows"], "batches", result["images"], "files OK", flush=True)


TOKEN_COUNTS = (672, 176779, 554714)
REGISTRY = "registered_images.sqlite3"


def file_at(folder, relative, expected):
    require(not Path(relative).is_absolute() and ".." not in Path(relative).parts, relative)
    for path in (folder / "incoming" / relative, WEB / relative):
        if path.is_file() and digest(path) == expected:
            return path
    return None


def db_path(eid):
    require(eid.startswith("legacy_") and len(eid) == 71 and
            all(c in "0123456789abcdef" for c in eid[7:]), "Invalid source ID")
    return f"experiments/{eid}.sqlite3"


@contextmanager
def connect(path, *, edit=False):
    db = sqlite3.connect(path.resolve().as_uri() + ("?mode=rw" if edit else "?mode=ro"), uri=True)
    try:
        with db:
            yield db
    finally:
        db.close()


def make_artist_map(old, group_list, stamp):
    def key(s):
        return s.strip().casefold()
    existing = {key(a["name"]): a for a in old["artists"]}
    require(len(existing) == len(old["artists"]), "Ambiguous artist names")
    added = []
    bindings = {}
    for name in sorted({g["artist"] for g in group_list}):
        require(Path(name).name == name and name not in ("", ".", ".."), "Invalid artist")
        node = PROJECT.parent / "design" / "画风" / name
        node_ref = str(node) if (node / "tags.txt").is_file() else None
        previous = existing.get(key(name))
        if previous:
            ref = previous.get("nodeRef")
            require(not ref or Path(ref) == node, "Artist node conflicts with current artist")
            bindings[name] = previous["id"]
        else:
            aid = "artist_" + hashlib.sha256(key(name).encode()).hexdigest()[:20]
            added.append(dict(id=aid, name=name, nodeRef=node_ref, coverPath=None, pinned=False, createdAt=stamp))
            bindings[name] = aid
    require(len(set(bindings.values())) == len(bindings), "Ambiguous artist assignment")
    require(len({a["id"] for a in old["artists"] + added}) == len(old["artists"]) + len(added),
            "Artist ID collision")
    return bindings, added


def staged_db(folder, root, group, rows, artist_id, token, asset_names):
    """Copy one verified rehearsal DB. Only the two metadata records are adapted."""
    from tools.legacy_compare_studio_rehearsal import identity
    from tools.legacy_compare_studio_files import image_path

    eid = "legacy_" + group["id"]
    relative = db_path(eid)
    source = root / relative
    receipt = folder / "done" / (eid + ".json")
    dest = folder / "incoming" / relative
    key = [VERSION, token, artist_id, str(WEB), digest(source)]
    if receipt.exists():
        mark = read(receipt)
        require(mark["key"] == key, "Incompatible stage checkpoint")
        if file_at(folder, relative, mark["sha256"]):
            return mark
    require(not (WEB / relative).exists(), f"Unrecognized destination {relative}")
    dest.parent.mkdir(exist_ok=True, parents=True)
    temp = dest.with_suffix(".building")
    shutil.copyfile(source, temp)
    require(digest(temp) == key[-1], "Source changed during copy")
    with connect(temp, edit=True) as db:
        require(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", f"Corrupt source {eid}")
        h, s = map(json.loads, db.execute("SELECT header,summary FROM meta WHERE id=1").fetchone())
        require(h["id"] == s["id"] == eid and h["storage"] == "sqlite" and not h.get("activeJobId"), eid)
        require(h["legacySources"] == [group["id"], *group.get("aliases", [])], "Wrong aliases")
        require(s["caseCount"] == len(rows) and s["variantCount"] == len(group["plan"]) and
                s["succeededCount"] == s["runnableCount"] == len(rows)*len(group["plan"]) and
                s["pendingCount"] == 0, f"Wrong stored counts {eid}")
        source_id = group["source"]
        ids = [v["id"] for v in group["plan"]]
        require(h["variants"][0]["id"] == ids[source_id] and h["variants"][0]["role"] == "baseline"
                and sorted(v["id"] for v in h["variants"]) == sorted(ids), "Source variant mismatch")
        h["artistId"] = s["artistId"] = artist_id
        h["legacyCatalog"] = token
        used = set()
        for variant in h["variants"]:
            override = variant.get("vibeOverride") or {}
            if override.get("mode") != "image_vibe":
                continue
            final = []
            for path in override["paths"]:
                p = Path(path)
                require(p.parent == root / "history_vibes" and p.name in asset_names, "Unknown Vibe")
                final.append(str(WEB / "history_vibes" / p.name))
                used.add(p.name)
            require(final, "Missing Vibe references")
            override["paths"] = final
        header = json.dumps(h, ensure_ascii=False, separators=(",", ":"))
        require("compare-rehearsal-" not in header, "Temporary path in header")
        db.execute("UPDATE meta SET header=?,summary=? WHERE id=1",
                   (header, json.dumps(s, ensure_ascii=False, separators=(",", ":"))))
        positions = {vid: n for n, vid in enumerate(ids)}
        fixes = 0
        sources = db.execute("SELECT seq,cid,data FROM source ORDER BY seq")
        cells = iter(db.execute("SELECT seq,vid,data,runnable,done,dkey FROM cell ORDER BY seq,col"))
        for row, (seq, cid, raw) in zip(rows, sources, strict=True):
            case = json.loads(zlib.decompress(raw))
            require(case["id"] == cid == identity(row) and case["origin"]["ref"] == row["ref"]
                    and case["origin"]["group"] == row["experiment"], "Source identity mismatch")
            paths = [str(image_path(url)) for url in row["images"]]
            require(case["template"]["sourceImage"]["sourcePath"] == paths[source_id] and
                    case["template"]["seed"] == row["seed"], "Incorrect source or seed")
            for variant in h["variants"]:
                i, vid, raw, runnable, done, dkey = next(cells)
                data = zlib.decompress(raw)
                cell = json.loads(data)
                require(seq == i and vid == variant["id"] and done and runnable and
                        not cell["isNoOp"] and cell["status"] == "succeeded" and
                        cell["resultImage"]["path"] == paths[positions[vid]] and
                        cell["resultImage"]["seed"] == row["seed"] and
                        b"compare-rehearsal-" not in data and "compare-rehearsal-" not in dkey,
                        f"Invalid result {eid} {seq} {vid}")
                override = bool(cell.get("cellOverride"))
                require(override == (int(vid) in row.get("corrections", [])), "Correction mismatch")
            fixes += bool(row.get("corrections"))
        require(next(cells, None) is None, f"Unexpected extra cells {eid}")
    temp.replace(dest)
    mark = dict(key=key, sha256=digest(dest), summary=s, corrections=fixes,
                cover=str(image_path(rows[0]["images"][source_id])), assets=sorted(used))
    write(receipt, mark)
    return mark


def stage_assets(folder, root, expected):
    assets = {}
    for source in (root / "history_vibes").glob("*.bin"):
        require(digest(source) == source.stem, "Vibe digest mismatch")
        name = source.name
        rel = "history_vibes/" + name
        if rel in expected:
            require(expected[rel][1] == source.stem, "Vibe naming conflict")
        elif not file_at(folder, rel, source.stem):
            dest = folder / "incoming" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
            require(digest(dest) == source.stem, "Failed Vibe copy")
        assets[name] = source.stem
    require(len(assets) == 51, "Invalid Vibe set")
    return assets


def existing_paths(backup_dir, old):
    from tags_machine_core.web.services.result_index import image_path_key
    result = set()
    for item in old["experiments"]:
        record = read(backup_dir / "experiments" / (item["id"] + ".json"))
        for case in record["cases"]:
            src = (case["template"].get("sourceImage") or {}).get("sourcePath")
            paths = [(cell.get("resultImage") or {}).get("path") for cell in record["cells"].get(case["id"], {}).values()]
            for p in [src, *paths]:
                if p:
                    result.add(image_path_key(Path(os.path.abspath(p))))
    return result

def stage_registry(folder, old, batches, token):
    from tags_machine_core.web.services.result_index import image_path_key
    from tools.legacy_compare_studio_files import image_path

    receipt = folder / "done" / "registry.json"
    if receipt.exists():
        marker = read(receipt)
        if marker["token"] == token and file_at(folder, REGISTRY, marker["sha256"]):
            return marker
    require(not (WEB / REGISTRY).exists(), "Image registry already exists")
    previous = existing_paths(folder / "compare_v2", old)
    unique_rows, images = set(), set()
    valid_roots = (Path("G:/ai_auto"), Path("D:/AI/design/auto"))
    days = set()
    refs = set()
    for batch in batches.values():
        for row in batch:
            keys = []
            for url in row["images"]:
                path = image_path(url)
                day = path.parent.parent
                if day not in days:
                    require(day.parent in valid_roots and day.name.isdigit() and len(day.name) == 8
                            and day.resolve() == day, f"Unrecognized folder {day}")
                    days.add(day)
                require(".." not in path.parts and path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"),
                        f"Invalid image {path}")
                key = image_path_key(path)
                require(key not in previous, f"Already in Web {row['ref']}")
                keys.append(key)
            batch_key = hashlib.sha256(b"".join(sorted(keys))).digest()
            require(batch_key not in unique_rows and row["ref"] not in refs, "Duplicate source row")
            require(images.isdisjoint(keys) and len(set(keys)) == len(keys), "Duplicate historical image")
            refs.add(row["ref"])
            unique_rows.add(batch_key)
            images.update(keys)
    counts = len(batches), len(unique_rows), len(images)
    require(counts == TOKEN_COUNTS and len(days) == 303, f"Unexpected inventory {counts}")
    dest = folder / "incoming" / REGISTRY
    dest.parent.mkdir(exist_ok=True)
    temp = dest.with_suffix(".building")
    db = sqlite3.connect(temp)
    try:
        with db:
            db.execute("DROP TABLE IF EXISTS images")
            db.execute("CREATE TABLE images(path_key BLOB PRIMARY KEY) WITHOUT ROWID")
            db.executemany("INSERT INTO images VALUES(?)", ((k,) for k in sorted(images)))
        require(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", "Registry integrity")
        require(db.execute("SELECT count(*) FROM images").fetchone()[0] == len(images), "Registry count")
    finally:
        db.close()
    temp.replace(dest)
    marker = dict(token=token, sha256=digest(dest), originalPaths=len(previous), days=len(days),
                  batches=len(unique_rows), registeredImages=len(images))
    write(receipt, marker)
    print("Deduplication and registry", marker, flush=True)
    return marker


def stage(folder, *, stop_after=None):
    from tools import legacy_compare_studio_rehearsal as replay
    from tools.legacy_compare_studio_report import web_unchanged
    record = check_backup(folder)
    snap = folder / "compare_v2"
    old = read(snap / "index.json")
    require(web_unchanged(CATALOG, snap), "Backup does not match the approved Web snapshot")
    verify_original(folder, record)
    require(REGISTRY not in record["files"], "There is already an image registry")
    preflight = read(CHECK / "checks.json")
    report = read(CHECK / "report.json")["summary"]
    root = Path(preflight["root"]).resolve()
    token, groups, batches = replay.inputs(CATALOG)
    require((root / "rehearsal").read_text(encoding="utf8") == preflight["stamp"]
            and root != WEB.resolve() and preflight["token"] == token == report["token"]
            and not preflight["blocked"] and not preflight["errors"] and report["webUnchanged"]
            and report["ready"] == report["groups"] == len(groups) == 672, "Stale rehearsal")
    proof = read(CATALOG / "web_plan_evidence.json")
    require(len(proof["groups"]) == 673 and sum(g["count"] for g in proof["groups"]) == 176779
            and all(g["tier"] in {"newStyle", "cols", "emptyStyle", "edit", "vibe", "mixed"}
                    for g in proof["groups"]), "Recheck Web matches")
    bindings, new_artists = make_artist_map(old, groups.values(), record["time"])
    previous_ids = {s["id"] for s in old["experiments"]}
    order = sorted(groups, key=lambda k: (-len(batches[k]), k))
    require(previous_ids.isdisjoint("legacy_" + k for k in order), "Unexpected existing experiment")
    require(shutil.disk_usage(folder).free > 1200*1024**2, "Insufficient disk space")
    assets = stage_assets(folder, root, record["files"])
    registry = stage_registry(folder, old, batches, token)
    files = {REGISTRY: registry["sha256"]}
    files.update({"history_vibes/" + name: v for name, v in assets.items()
                  if "history_vibes/" + name not in record["files"]})
    summaries, covers, all_assets = [], {}, set()
    fixes = 0
    timer = time.monotonic()
    for n, k in enumerate(order, 1):
        group = groups[k]
        artist = bindings[group["artist"]]
        part = staged_db(folder, root, group, batches[k], artist, token, assets)
        s = part["summary"]
        covers.setdefault(artist, part["cover"])
        files[db_path(s["id"])] = part["sha256"]
        all_assets.update(part["assets"])
        summaries.append(s)
        fixes += part["corrections"]
        if n in (1, 2, 10) or n % 80 == 0 or n == len(order):
            print("Staged", n, "/", len(order), sum(s["caseCount"] for s in summaries),
                  "rows", round(time.monotonic()-timer, 1), "s", flush=True)
        if n == stop_after:
            print("Stopped before publication for checkpoint test", flush=True)
            return
    require(all_assets == set(assets), f"Unexpected Vibe references {len(all_assets)}")
    require(fixes == 5323, f"Expected 5323 corrected rows, found {fixes}")
    for artist in new_artists:
        artist["coverPath"] = covers[artist["id"]]
    expected = dict(old, artists=old["artists"] + new_artists, experiments=old["experiments"] + summaries)
    require(len(expected["artists"]) == 23 and len(expected["experiments"]) == 720 and
            sum(e["caseCount"] for e in expected["experiments"]) == 179683, "Unexpected target summary")
    require(set(files).isdisjoint(record["files"]), "Would overwrite existing data")
    write(folder / "next_index.json", expected)
    plan = dict(version=VERSION, time=now(), token=token, backup=str(folder),
                original=record["files"]["index.json"][1], result=digest(folder / "next_index.json"),
                groups=len(summaries), batchCount=registry["batches"], cells=registry["registeredImages"],
                newArtists=len(new_artists), bindings=bindings, alias=proof["alias"],
                assets=assets, corrections=fixes, files=files)
    write(folder / "plan.json", plan)
    print("Ready to publish", len(files), "new files", len(new_artists), "new artists", flush=True)


def verify_original(folder, backup_record):
    # Unrelated history cache refreshes don't alter any migration decision.
    for name, (size, sha) in backup_record["files"].items():
        if name.startswith("history_cache/"):
            continue
        path = WEB / name
        require(path.is_file() and path.stat().st_size == size and digest(path) == sha,
                f"Workspace changed since backup: {name}")
    expected = set(backup_record["files"])
    if (folder / "plan.json").exists():
        expected.update(plan_for(folder)["files"])
    for file in (WEB / "experiments").glob("*"):
        rel = file.relative_to(WEB).as_posix()
        require(rel in expected, f"Unrecognized experiment file {rel}")

def plan_for(folder):
    require(folder.resolve().parent == BACKUPS.resolve(), "Use the migration backup directory")
    plan = read(folder / "plan.json")
    require(plan["version"] == VERSION and folder.resolve() == Path(plan["backup"]).resolve(),
            "Unrecognized migration plan")
    require((plan["groups"], plan["batchCount"], plan["cells"]) == TOKEN_COUNTS, "Incomplete transfer")
    require(digest(folder / "next_index.json") == plan["result"], "Index artifact changed")
    return plan


def already_published(folder, plan):
    target_ids = {p.stem for p in map(Path, plan["files"]) if p.parent.name == "experiments"}
    require(len(target_ids) == plan["groups"], "Invalid target experiment list")
    idx = read(WEB / "index.json")
    matches = [item["id"] for item in idx["experiments"] if item["id"] in target_ids]
    if not matches:
        return False
    require(set(matches) == target_ids and len(matches) == len(target_ids),
            "Partial or duplicate target IDs, refusing to overwrite Web changes")
    for eid in matches:
        with connect(WEB / db_path(eid)) as db:
            header = json.loads(db.execute("SELECT header FROM meta WHERE id=1").fetchone()[0])
            require(header["id"] == eid and header.get("legacyCatalog") == plan["token"],
                    f"Conflicting experiment {eid}")
    require((WEB / REGISTRY).is_file(), "Missing image registry")
    return True


def publication_ready(folder, plan):
    backup_record = check_backup(folder)
    verify_original(folder, backup_record)
    source_check = read(folder / "files.json")
    require(not source_check["errors"] and source_check["token"] == plan["token"] and
            (source_check["rows"], source_check["images"]) == TOKEN_COUNTS[1:], "Source check incomplete")
    for name, checksum in plan["files"].items():
        dest = WEB / name
        require(dest.resolve().is_relative_to(WEB.resolve()) and not dest.is_symlink(), name)
        require(((folder / "incoming") / name).resolve().is_relative_to((folder / "incoming").resolve()), name)
        if dest.exists():
            require(digest(dest) == checksum, f"Would overwrite {name}")
        else:
            require(file_at(folder, name, checksum), f"Invalid staged file {name}")
    require(digest(WEB / "index.json") == plan["original"], "Target index changed")


def publish(folder):
    """The UI sees all new entries in one index replace, always after the data files."""
    plan = plan_for(folder)
    if already_published(folder, plan):
        print("Already imported. Added 0 groups, 0 cases. No writes.")
        return
    state = PROJECT / "runtime" / "dev_web.json"
    require(not state.exists(), "Stop the local Web server when idle before publishing")
    publication_ready(folder, plan)
    source_index = folder / "next_index.json"
    for name in plan["files"]:
        dest = WEB / name
        if dest.is_file():
            continue  # A previous interrupted move was verified by publication_ready.
        dest.parent.mkdir(exist_ok=True)
        staged = folder / "incoming" / name
        # On Windows rename never overwrites a destination. Both paths are on the same volume.
        staged.rename(dest)
    require(not state.exists() and digest(WEB / "index.json") == plan["original"],
            "Web was started or the index changed while publishing")
    write(WEB / "index.json", read(source_index))
    require(digest(WEB / "index.json") == plan["result"], "Index publish verification failed")
    write(folder / "published.json", dict(time=now(), index=plan["result"], token=plan["token"]))
    print("Published", *TOKEN_COUNTS, flush=True)


def verify_files(folder, plan):
    """Verify the original workspace and each transferred database, including commit metadata."""
    old = check_backup(folder)
    original = read(folder / "compare_v2" / "index.json")
    target = read(WEB / "index.json")
    require(len({x["id"] for x in target["experiments"]}) == len(target["experiments"]), "Duplicate experiment")
    require(len({x["id"] for x in target["artists"]}) == len(target["artists"]), "Duplicate artist ID")
    for key in ("artists", "experiments"):
        items = {item["id"]: item for item in target[key]}
        require(all(items.get(item["id"]) == item for item in original[key]), "Original " + key + " changed")
    for key in original.keys() - {"artists", "experiments"}:
        require(original[key] == target.get(key), "Original setting changed: " + key)
    for name, (_, sha) in old["files"].items():
        if name != "index.json" and not name.startswith("history_cache/"):
            require(digest(WEB / name) == sha, f"Old data changed: {name}")
    for name, sha in plan["files"].items():
        require(digest(WEB / name) == sha, f"Transferred file changed: {name}")
    require(digest(WEB / "index.json") == plan["result"], "Target index differs")
    with connect(WEB / REGISTRY) as db:
        require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "Registry corruption")
        require(db.execute("SELECT count(*) FROM images").fetchone()[0] == plan["cells"], "Bad registry count")
    for key, sha in plan["assets"].items():
        require(digest(WEB / "history_vibes" / key) == sha, "Invalid Vibe installed")
    print("Verified existing data, all staged file digests, image registry and 51 assets", flush=True)


def verify(folder):
    from tags_machine_core.web.services.result_index import ResultIndex
    from tools import legacy_compare_studio_rehearsal as replay
    from PIL import Image
    plan = plan_for(folder)
    require(already_published(folder, plan), "Not published")
    verify_files(folder, plan)
    token, groups, batches = replay.inputs(CATALOG)
    require(token == plan["token"], "Manifest differs")
    replay.initialize(CATALOG, WEB)
    store = replay.store
    resolver = ResultIndex(roots=[], image_registry=WEB / REGISTRY)
    idx = store.get_index()
    summary = {item["id"]: item for item in idx["experiments"]}
    report = []
    for k in sorted(groups, key=lambda k: -len(batches[k])):
        group = groups[k]
        rows = batches[k]
        eid = "legacy_" + k
        s = summary[eid]
        receipt = folder / "verification" / (eid + ".json")
        if receipt.exists():
            done = read(receipt)
            if done["sha"] == plan["files"][db_path(eid)]:
                report.append(done)
                continue
        with store._rows(eid).connection() as db:
            require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "Corrupt experiment " + eid)
            _, counts = store._rows(eid).meta(db)
            require(counts == s, "Index / database mismatch")
        page = store.get_experiment(eid, limit=2, stats=True)
        last = store.get_experiment(eid, offset=len(rows)-1, limit=1)
        require(page["page"]["total"] == s["caseCount"] == len(rows) and not page["page"]["pendingCount"]
                and s["artistId"] == page["artistId"] == plan["bindings"][group["artist"]]
                and last["cases"][0]["id"] == replay.identity(rows[-1]), "Incorrect page " + eid)
        preview = store.preview_experiment_run(eid, sample_limit=0)
        expected = len(rows)*len(group["plan"])
        require(preview["totalCells"] == preview["alreadyDoneCount"] == expected and
                all(preview[k] == 0 for k in ("runnableCount", "noopCount", "duplicateEffectiveCount", "failedCount")),
                f"Unexpected generation state {eid}")
        case = page["cases"][0]
        for cell in page["cells"][case["id"]].values():
            path = resolver.resolve_image(cell["resultImage"]["path"])
            with Image.open(path) as img:
                require(min(img.size) > 0, f"Dimensions missing {path}")
        # Resolve the actual stored references with the legacy source metadata.
        # No generation call, no job manager, no renderer or backend submission.
        replay.replay_row(page, case, rows[0], group, live=True)
        done = dict(id=eid, sha=plan["files"][db_path(eid)], rows=len(rows), completed=expected,
                    columns=len(page["variants"]), origin=rows[0]["ref"], artist=group["artist"],
                    source=group["source"], title=group["title"])
        write(receipt, done)
        report.append(done)
        if len(report) % 100 == 0:
            print("Verified", len(report), "of", len(groups), flush=True)
    totals = len(report), sum(x["rows"] for x in report), sum(x["completed"] for x in report)
    require(totals == TOKEN_COUNTS, str(totals))
    result = dict(time=now(), artists=len(idx["artists"]), experiments=len(summary),
                  cases=sum(e["caseCount"] for e in summary.values()), addedGroups=totals[0],
                  addedRows=totals[1], addedCells=totals[2], pending=0, sampleImages=sum(x["columns"] for x in report),
                  verifiedGroups=report)
    write(folder / "verified.json", result)
    print("Verified", totals, "sample images", result["sampleImages"], "pending", result["pending"])


def check_web(folder):
    """Read-only smoke test of every published experiment through the running Web API."""
    import sys
    from urllib.parse import urlencode
    from html import escape
    sys.path.insert(0, str(PROJECT / ".agents" / "skills" / "compare-studio" / "scripts"))
    from client import CompareClient

    runtime = read(PROJECT / "runtime" / "dev_web.json")
    require(Path(runtime["root"]).resolve() == PROJECT, "Wrong local server")
    client = CompareClient(server="http://127.0.0.1:" + str(runtime["backend_port"]))
    plan = plan_for(folder)
    expected = read(folder / "next_index.json")
    old = read(folder / "compare_v2" / "index.json")
    current = client.request("GET", "/compare/v2/index")
    require(all(current.get(k) == expected.get(k) for k in ("artists", "experiments", "reviewedExperimentIds")),
            "Web index differs from published workspace")
    listing = {a["id"]: a["name"] for a in current["artists"]}
    incoming = [s for s in current["experiments"] if s["id"].startswith("legacy_")]
    require(len(incoming) == plan["groups"], "Wrong number of published experiments")
    count, last_pages, paths, views = 0, 0, 0, 0
    table = []
    drives = set()
    milestones = set()
    alias = plan["alias"][0]
    for i, summary in enumerate(incoming):
        eid = summary["id"]
        artist = summary["artistId"]
        url = "/compare/v2/experiments/" + eid
        first = client.request("GET", url + "?limit=1&offset=0")
        page = first["page"]
        require(first["artistId"] == artist and page["total"] == summary["caseCount"]
                and len(first["cases"]) == 1 and not page["pendingCount"] and
                not first.get("activeJobId") and first["legacyCatalog"] == plan["token"], eid)
        cell_row = first["cells"][page["ids"][0]]
        require(len(cell_row) == summary["variantCount"] and
                all(c["status"] == "succeeded" and c["resultImage"]["path"] for c in cell_row.values()),
                "Missing first row " + eid)
        count += len(cell_row)
        source = first["variants"][0]["id"]
        if page["total"] >= 1000:
            last = client.request("GET", url + "?limit=1&offset=" + str(page["total"]-1))
            require(last["page"]["offset"] == page["total"]-1 and
                    len(last["cases"]) == 1 and last["page"]["ids"] != page["ids"], "Paging failed")
            last_pages += 1
        path = Path(cell_row[source]["resultImage"]["path"])
        tags = set(summary["experimentTags"])
        needed = tags - milestones
        if (i < 2 or eid == "legacy_" + alias or needed or path.drive not in drives
                or ("nonzero" not in milestones and source != "0")):
            query = urlencode(dict(experiment_id=eid, limit=12, item_limit=1))
            groups = client.request("GET", "/compare/v2/artists/" + artist + "/diff-groups?" + query)
            require(groups["totalGroups"] > 0 and all(len(g["items"]) == 1 for g in groups["groups"]),
                    "Diff groups failed")
            views += 1
            if len(groups["groups"]) == groups["totalGroups"]:
                require(sum(g["totalCount"] for g in groups["groups"]) == summary["succeededCount"], eid)
            for cell in cell_row.values():
                file = Path(cell["resultImage"]["path"])
                meta = client.request("GET", "/results/image-metadata?" + urlencode({"path": str(file)}))
                require(Path(meta["path"]) == file and meta["size_bytes"] == file.stat().st_size,
                        "Web image path check failed")
                paths += 1
            milestones.update(tags)
            if source != "0":
                milestones.add("nonzero")
            drives.add(path.drive)
        query = urlencode(dict(artist=artist, exp=eid, view="matrix"))
        href = escape(client.frontend_base + "/#/compare?" + query, quote=True)
        key = " / ".join(t[:8] for t in first["legacySources"])
        table.append(f'<tr><td>{escape(listing[artist])}</td><td><a href="{href}">{escape(first["name"])}</a>'
                     f'<small>{escape(key)}</small></td><td>{source}</td><td>{summary["variantCount"]}</td>'
                     f'<td>{page["total"]:,}</td><td>{summary["succeededCount"]:,}</td></tr>')
        if (i+1) % 150 == 0:
            print("Web", i+1, flush=True)
    require(len(drives) == 2 and count == 2196 and last_pages == 29, "Incomplete Web checks")
    result = dict(time=now(), frontend=client.frontend_base, groups=len(incoming), samples=count,
                  largeLastPages=last_pages, groupViews=views, viaImageMetadata=paths,
                  oldExperiments=len(old["experiments"]), experiments=len(current["experiments"]),
                  artists=len(listing), rows=sum(s["caseCount"] for s in current["experiments"]))
    write(folder / "web_check.json", result)
    print(result)
    verified = read(folder / "verified.json")
    require(verified["addedGroups"] == plan["groups"] and verified["pending"] == 0, "Incomplete verification")
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Compare Studio 正式迁移记录</title>
<style>
body{{font:15px/1.65 system-ui,sans-serif;background:#f6f7f9;color:#183645;margin:auto;padding:32px 4%;max-width:1270px}}
header,small{{display:block;font-size:13px;color:#526573}} h1{{font-size:26px;margin:8px 0}}
a{{color:#126487;text-decoration:none}}a:hover{{text-decoration:underline}}section{{padding:18px 21px;background:white;border-radius:12px}}
input{{padding:9px 12px;border:1px solid #bdcbd5;border-radius:7px;width:min(65%,420px);margin:20px 10px 10px 0}}
table{{border-collapse:collapse;background:white;width:100%;font-size:14px}}td,th{{border-bottom:1px solid #dce6ea;padding:11px;text-align:left}}
th{{background:#e4ecef;position:sticky;top:0;white-space:nowrap}}td:first-child,td:nth-child(2){{overflow-wrap:anywhere;min-width:135px}}
td:nth-child(n+3){{text-align:right;font-variant-numeric:tabular-nums}}b{{color:#136d61}}
</style><header>COMPARE STUDIO　/　正式迁移记录　·　{result["time"].replace("T"," ")}</header>
<h1>已导入 672 个实验，待生成 0 格</h1>
<section>本次新增 <b>176,779 行</b>、<b>554,714 个成功图位</b>。新增 18 个画风，复用 2 个画风。
原有 48 个实验保留。迁移后共 {len(listing)} 个画风、{len(current["experiments"])} 个实验、{result["rows"]:,} 行。<p>
原清单 673 组中一对模型别名共用一个实验。51 份 Vibe 编码中新增 45 份，复用 6 份。原图继续从 D、G 盘读取。
仅登记本次导入的图片路径。迁移未调用出图接口。</p>
<small>全部实验的数据库完整性、生成状态和 Web 首行已核对。逐组抽查第一批的原图和配方，共 2,196 张。
另检查了 {last_pages} 个千行以上实验的末页。点击标题在本机 Web 打开实验。</small></section>
<input type="search" placeholder="搜索画风、实验或源组编号"><span id="count"></span>
<table><thead><tr><th>画风</th><th>实验 / 源组编号</th><th>起点</th><th>列</th><th>行数</th><th>已完成图位</th></tr></thead>
<tbody>{''.join(table)}</tbody></table><script>
const input=document.querySelector('input'),rows=Array.from(document.querySelectorAll('tbody tr'));
input.oninput=()=>{{
 let n=0;
 for(const row of rows){{
 row.hidden=!row.textContent.toLowerCase().includes(input.value.trim().toLowerCase());
 if(!row.hidden)n++;
 }}
 document.querySelector('#count').textContent=n+' 组';
}};
input.oninput();
</script></html>"""
    (CHECK / "imported.html").write_text(html, encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["backup", "sources", "stage", "ready", "publish", "verify", "check-web"])
    parser.add_argument("--backup", type=str, help="Name of a local compare_v2_backups subfolder")
    parser.add_argument("--resume", action="store_true", help="Re-use successful source check chunks")
    args = parser.parse_args()
    with exclusive():
        if args.step == "backup":
            backup()
            return
        require(args.backup and Path(args.backup).name == args.backup, "Specify --backup NAME")
        folder = BACKUPS / args.backup
        require(folder.resolve().parent == BACKUPS.resolve(), "Unsafe directory")
        if args.step == "sources":
            check_sources(folder, resume=args.resume)
        elif args.step == "stage":
            if (folder / "plan.json").exists() and already_published(folder, plan_for(folder)):
                print("Already published, no changes")
            else:
                stage(folder)
        elif args.step == "ready":
            publication_ready(folder, plan_for(folder))
            print("Ready")
        elif args.step == "publish":
            publish(folder)
        elif args.step == "verify":
            verify(folder)
        elif args.step == "check-web":
            check_web(folder)


if __name__ == "__main__":
    main()
