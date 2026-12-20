from contextlib import closing
import json
from threading import Event

import pytest
from PIL import Image, PngImagePlugin

from tools import legacy_compare_audit as audit
from tools import legacy_compare_gallery as gallery
from tools import legacy_compare_full as full
from tools import legacy_compare_scan as inventory
from tools import legacy_compare_tasks as jobs


def test_nested_grids_preserve_all_earlier_indices():
    for n in range(1, 530):
        old = {0, n // 2, n - 1}
        for points in (3, 5, 9, 17):
            grid = jobs.sample_indices(n, points)
            assert old <= grid and len(grid) == min(n, points)
            assert min(grid) == 0 and max(grid) == n - 1
            old = grid


def make_batch(folder, variant, artist="a"):
    folder.mkdir(parents=True)
    for slot, prompt in enumerate(("base", variant)):
        info = PngImagePlugin.PngInfo()
        info.add_text("artist", artist)
        info.add_text("Comment", json.dumps({"seed": 11, "prompt": prompt, "uc": ""}))
        Image.new("RGB", (3, 3)).save(folder / f"name_11_{slot}.png", pnginfo=info)


def index(out, root):
    db_path = out / "inventory.sqlite3"
    with closing(inventory.connect(db_path)) as db:
        inventory.initialize(db)
        inventory.scan_root(db_path, str(root), "20250101", Event(), False)
        summary = inventory.summarize(db, str(root), "20250101")
    (out / "summary.json").write_text(json.dumps({"roots": {str(root): summary},
        "start": "20250101", "total": summary["total"]}), "utf-8")


def test_deepen_detects_intermittent_changes_and_reuses_samples(tmp_path):
    root = tmp_path / "archive"
    for i in range(32):
        path = root / "20250101" / f"task_1735751507_1_{1735751600+i}"
        make_batch(path, "base" if i == 8 else "base, new")
    index(tmp_path, root)
    data = audit.run_scan(tmp_path)
    group, = data["groups"]
    assert group["before"] == audit.EXACT
    assert group["after"] == audit.MIXED
    assert [r["index"] for r in group["rows"]] == sorted(jobs.sample_indices(32, 17))
    assert data["scan"] == {"read": 34}
    report = audit.summarize(data)
    assert report["total"]["new_mixed"] == report["total"]["lost_content"] == 1
    assert report["patterns"] == {"差异时有时无": 1}
    assert report["total"]["candidates"] == 0
    assert audit.audit(tmp_path)["scan"] == {"cached": 34}


def test_visible_types_can_recur_after_switching():
    group = dict(after=audit.MIXED, rows=[{"types": [t]} for t in ("参数", "负面", "无可见差异")])
    assert audit.variation(group) == "未观察到类型回切"
    group["rows"].append({"types": ["参数"]})
    assert audit.variation(group) == "类型反复出现"


def test_repeats_require_matching_content_and_different_tasks(tmp_path):
    root = tmp_path / "archive"
    for task, worker, word, artist in [(0, 1, "base, new", "a"), (0, 2, "base, new", "a"),
                                       (1, 1, "new, base", "a"), (2, 1, "base, new", "b"),
                                       (3, 1, "base", "a"), (4, 1, "base, other", "a")]:
        for i in range(6):
            folder = root / "20250101" / f"job_{1735751500+task}_{worker}_{1735751600+i}"
            make_batch(folder, word, artist)
    index(tmp_path, root)
    data = audit.run_scan(tmp_path)
    assert data["scan"] == {"read": 72}
    assert all(len(group["rows"]) == 6 for group in data["groups"])
    snapshot = json.loads((tmp_path / "audit_samples.json").read_text("utf-8"))
    audit.publish(tmp_path, snapshot)
    summary = json.loads((tmp_path / "audit.json").read_text("utf-8"))
    assert summary["total"]["candidates"] == 5
    assert summary["total"]["fully_sampled_candidates"] == 5
    assert summary["total"]["distinct"] == 3
    recurring, = summary["recurring"]
    assert len(recurring["tasks"]) == 2 and recurring["groups"] == 3
    assert not recurring["exact"]
    assert (tmp_path / "audit.html").read_text("utf-8").count('class="group"') == 6
    data["groups"] = [g for g in data["groups"] if g["task"].endswith("00")]
    assert not audit.summarize(data)["recurring"]


def test_gallery_preserves_per_sample_offsets_and_escapes_text(tmp_path):
    root = tmp_path / "root with spaces"
    for i, text in enumerate(["base, new", "new, base"]):
        folder = root / "20250101" / f"job_1735751507_1_{1735751600+i}"
        make_batch(folder, text, artist="</script><script>example")
    index(tmp_path, root)
    audit.run_scan(tmp_path)
    item, = gallery.build(tmp_path, check_files=True)
    assert item["batches"] == 2 and item["tasks"] == 1
    assert item["slots"] == [0, 1]
    assert len(item["edits"]) == 2
    assert [item["edits"][r["diff"]][0][0]["正面"]["插入位置"][0][1]
            for r in item["samples"]] == [1, -1]
    assert item["samples"][0]["images"] == [(folder / f"name_11_{i}.png").as_uri() for i in (0, 1)]
    html = gallery.render([item])
    assert "</script><script>example" not in html
    assert "__EXPERIMENT_DATA__" not in html
    (folder / "name_11_1.png").write_bytes(b"")
    with pytest.raises(ValueError, match="File changed"):
        gallery.build(tmp_path, check_files=True)


def test_gallery_never_combines_cached_files_with_different_prefixes(tmp_path):
    row = dict(path=str(tmp_path), seed=11, slots=[0, 1])
    index = {(tmp_path, 11, i): [(str(i), tmp_path / f"{i}_11_{i}.png", 1, 0)] for i in (0, 1)}
    with pytest.raises(ValueError, match="Mixed prefixes"):
        gallery.resolve(index, row, False)


def test_skip_duplicate_requests_before_audit_and_regroup(tmp_path):
    root = tmp_path / "archive"
    for task, prompts in enumerate([
        ["base", "one, two", "two, one"],
        ["base", "base", "one, two", "one, two", "two, one"],
        ["base", "base", "base"],
    ]):
        for i in range(2):
            folder = root / "20250101" / f"job_{1735751500+task}_1_{1735751600+i}"
            folder.mkdir(parents=True)
            for slot, prompt in enumerate(prompts):
                info = PngImagePlugin.PngInfo()
                info.add_text("artist", "a")
                info.add_text("Generation_time", str(slot))
                info.add_text("Comment", json.dumps(dict(seed=11, prompt=prompt, uc="")))
                Image.new("RGB", (3, 3)).save(folder / f"name_11_{slot}.png", pnginfo=info)
    index(tmp_path, root)
    data = audit.run_scan(tmp_path)
    assert audit.summarize(data)["total"]["all_duplicate"] == 2
    preview, = gallery.build(tmp_path)
    assert preview["batches"] == 4 and preview["slots"] == [0, 1, 2]
    groups, selected = full.plan(tmp_path)
    full.scan(tmp_path, selected)
    (exp,), report = full.regroup(groups, full.checked_rows(tmp_path, selected))
    assert exp["id"] == preview["id"]
    assert report["total"]["pairs"] == 8 and report["total"]["duplicates"] == 4
    assert exp["tasks"] == 2 and exp["batches"] == 4
    sample = next(s for s in exp["samples"] if "duplicates" in s)
    assert sample["duplicates"] == [[1, 0], [3, 2]]
    assert sample["sourceSlots"] == [0, 2, 4]
    assert [url.rsplit("_", 1)[1] for url in sample["images"]] == ["0.png", "2.png", "4.png"]


def test_dedup_uses_full_parameters_and_preserves_vibe_order(tmp_path):
    files = []
    for i, refs in enumerate([["a","b"], ["a","b"], ["b","a"], ["a","b"]]):
        path = tmp_path / f"name_11_{i}.png"
        info = PngImagePlugin.PngInfo()
        info.add_text("artist", "a")
        info.add_text("Comment", json.dumps(dict(seed=11, prompt="a", uc="",
            reference_image_multiple=refs, reference_strength_multiple=[.3 if i == 3 else .2, .1])))
        Image.new("RGB", (3, 3)).save(path, pnginfo=info)
        files.append(path)
    row = jobs.Row(tmp_path, 11, tuple(files))
    db_path = jobs.prepare(tmp_path)
    jobs.collect(db_path, "", [row], Event())
    with closing(jobs.connect(db_path)) as db:
        result = jobs.inspect_row(db, row, (0,1,2,3), full=True)
    assert result["duplicates"] == [[1, 0]]
    assert result["strengths"] == [[.2,.1],[.2,.1],[.3,.1]]
    assert len(result["edits"]) == 2


def test_partial_duplicates_keep_real_order_comparisons(tmp_path):
    root = tmp_path / "archive"
    for i, variant in enumerate(["base, new", "new, base"]):
        folder = root / "20250101" / f"job_1735751500_1_{1735751600+i}"
        make_batch(folder, "base, new")
        info = PngImagePlugin.PngInfo()
        info.add_text("artist", "a")
        info.add_text("Comment", json.dumps(dict(seed=11, prompt=variant, uc="")))
        Image.new("RGB", (3, 3)).save(folder / "name_11_2.png", pnginfo=info)
    index(tmp_path, root)
    data = audit.run_scan(tmp_path)
    assert audit.summarize(data)["total"]["distinct"] == 2
    preview = gallery.build(tmp_path)
    assert sorted(g["slots"] for g in preview) == [[0,1],[0,1,2]]
    groups, selected = full.plan(tmp_path)
    full.scan(tmp_path, selected)
    experiments, report = full.regroup(groups, full.checked_rows(tmp_path, selected))
    assert {g["id"] for g in experiments} == {g["id"] for g in preview}
    assert report["total"]["included"] == 2
    assert report["total"]["duplicates"] == 1 and report["total"]["pairs"] == 3


def test_full_scan_resume_split_merge_and_retry(tmp_path):
    root = tmp_path / "archive"
    for task, count in enumerate((12, 2)):
        for i in range(count):
            folder = root / "20250101" / f"job_{1735751500+task}_1_{1735751600+i}"
            # The sampled indices for size 12 are 0, 3, 6, 9 and 11.
            word = "match" if task or i == 1 else ("rare" if i == 2 else "original")
            make_batch(folder, f"base, {word}")
    index(tmp_path, root)
    audit.run_scan(tmp_path)
    groups, selected = full.plan(tmp_path)
    assert len(groups) == 2
    key = next(k for k, (n, _) in selected.items() if n == 12)
    rows = selected[key][1]
    full.scan(tmp_path, {key: (1, rows[:1])}, workers=1)
    with pytest.raises(ValueError, match="Missing checkpoint"):
        full.publish(tmp_path, groups, selected)
    assert not (tmp_path / "gallery.html").exists()
    stats = full.scan(tmp_path, selected, workers=2)
    assert stats["resumed"] == 1 and stats["read"] == 14 and stats["done"] == 14
    experiments, report = full.regroup(groups, full.checked_rows(tmp_path, selected))
    assert report["partial"]["distinct"] == 3
    assert report["all"]["distinct"] == 3 and report["all"]["single"] == 1
    assert report["total"]["new"] == report["total"]["shared"] == 1
    assert [e["batches"] for e in experiments] == [10, 3, 1]
    assert experiments[0]["samples"][experiments[0]["legacy"][0]]["folder"] == rows[11].folder.name
    assert len(experiments[1]["origins"]) == 2
    assert experiments[2]["discovered"]
    victim = rows[2].files[1]
    saved = victim.read_bytes()
    victim.write_bytes(b"")
    stats = full.scan(tmp_path, selected)
    assert stats["resumed"] == 13 and stats["errors"] == 1
    full.publish(tmp_path, groups, selected)
    report = json.loads((tmp_path / "full.json").read_text("utf-8"))
    assert report["all"]["distinct"] == 2 and report["total"]["excluded"] == 1
    assert len(report["rejected"]) == 1
    victim.write_bytes(saved)
    stats = full.scan(tmp_path, selected)
    assert stats["resumed"] == 13 and stats["read"] == 1
    full.publish(tmp_path, groups, selected)
    assert json.loads((tmp_path / "full.json").read_text("utf-8"))["all"]["distinct"] == 3
    assert (tmp_path / "gallery.html").exists() and (tmp_path / "full.html").exists()


def test_recovery_uses_only_another_complete_seed_from_the_same_batch(tmp_path):
    root = tmp_path / "archive"
    for i in range(2):
        folder = root / "20250101" / f"job_1735751500_1_{1735751600+i}"
        make_batch(folder, "base, new")
    for seed, slots in [(12, [0]), (13, [1, 2]), (14, [0, 1])]:
        for slot in slots:
            info = PngImagePlugin.PngInfo()
            info.add_text("artist", "a")
            info.add_text("Comment", json.dumps(dict(seed=seed, prompt="base, new" if slot else "base", uc="")))
            Image.new("RGB", (3, 3)).save(folder / f"name_{seed}_{slot}.png", pnginfo=info)
    index(tmp_path, root)
    audit.run_scan(tmp_path)
    groups, selected = full.plan(tmp_path)
    (folder / "name_11_0.png").write_bytes(b"")
    full.scan(tmp_path, selected)
    full.publish(tmp_path, groups, selected, recover=True)
    report = json.loads((tmp_path / "full.json").read_text("utf-8"))
    assert report["total"]["included"] == 2
    replacement, = report["recovered"]
    assert replacement["used"] == 14 and replacement["seed"] == 11
    assert [row.seed for _, row, _ in full.checked_rows(tmp_path, selected)] == [11, 14]
