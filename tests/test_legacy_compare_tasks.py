from contextlib import closing
import json
from threading import Event

from PIL import Image, PngImagePlugin

from tools import legacy_compare_scan as inventory
from tools import legacy_compare_tasks as jobs


def png(path, prompt="a, b", artist="test", seed=7, **extra):
    meta = PngImagePlugin.PngInfo()
    if artist:
        meta.add_text("artist", artist)
    meta.add_text("Comment", json.dumps(dict(prompt=prompt, seed=seed, uc="", **extra)))
    Image.new("RGB", (4, 4)).save(path, pnginfo=meta)


def test_task_and_worker_partitions_and_checkpoints(tmp_path, monkeypatch):
    root = tmp_path / "root"
    for i in range(9):
        kind = "second_name" if i == 8 else "job_name"
        worker = 2 if i == 7 else 1
        path = root / "20250101" / f"{kind}_1735751507_{worker}_{1735751509+i}"
        path.mkdir(parents=True)
        png(path / "comm_7_0.png")
        png(path / f"comm_7_{2 if i == 6 else 1}.png", prompt="a, b, c")
        (path / "comm_blank_0.jpg").touch()
    database = tmp_path / "inventory.sqlite3"
    with closing(inventory.connect(database)) as db:
        inventory.initialize(db)
        inventory.scan_root(database, str(root), "20250101", Event(), False)
        summary = inventory.summarize(db, str(root), "20250101")
    (tmp_path / "summary.json").write_text(json.dumps({"roots": {str(root): summary},
        "start": "20250101", "total": summary["total"]}), "utf-8")
    groups, unknown = jobs.plan(tmp_path)
    assert len(groups) == 4 and not unknown
    n, rows = groups["job_name", "1735751507", "1", (0, 1)]
    assert n == 6
    assert [r.folder.name[-2:] for r in rows] == ["09", "12", "14"]
    stop = Event()
    original = jobs.metadata

    def interrupt(path):
        stop.set()
        return original(path)

    monkeypatch.setattr(jobs, "metadata", interrupt)
    assert jobs.collect(jobs.prepare(tmp_path), "test", rows, stop) == {"read": 2}
    monkeypatch.setattr(jobs, "metadata", original)
    assert jobs.scan(tmp_path, groups) == {"read": 10, "cached": 2}
    report, tasks = jobs.analyze(tmp_path, groups, unknown)
    assert report["counts"]["tasks"] == {"仅类型一致": 1, "仅一批": 1}
    assert report["counts"]["groups"] == {"细节一致": 1, "仅一批": 3}
    assert report["total"]["pairs"] == 6
    assert jobs.report_html(report, tasks).count('class="task"') == 2
    rows[0].files[1].write_bytes(b"")
    assert jobs.scan(tmp_path, groups) == {"cached": 11, "error": 1}
    assert jobs.analyze(tmp_path, groups, unknown)[0]["total"]["errors"] == 1
    png(rows[0].files[1], seed=8)
    assert jobs.scan(tmp_path, groups) == {"cached": 11, "read": 1}
    assert jobs.analyze(tmp_path, groups, unknown)[0]["total"]["errors"] == 1
    png(rows[0].files[1], scale=5)
    assert jobs.scan(tmp_path, groups) == {"cached": 11, "read": 1}
    assert jobs.analyze(tmp_path, groups, unknown)[0]["counts"]["tasks"]["类型变化"] == 1


def test_direction_positions_and_no_reference_payload(tmp_path):
    rows = []
    for i, (before, after) in enumerate([("a, b", "x, a, b"), ("a, b", "a, b, x"),
                                         ("a, b", "b, a"), ("a, b", "a, b")]):
        files = tuple(tmp_path / f"sample{i}_7_{s}.png" for s in (0, 1))
        png(files[1], after, reference_image_multiple=["embedded payload"] if i == 3 else [])
        png(files[0], before, reference_image_multiple=[])
        rows.append(jobs.Row(tmp_path, 7, files))
    database = jobs.prepare(tmp_path)
    jobs.collect(database, "", rows, Event())
    with closing(jobs.connect(database)) as db:
        samples = [jobs.inspect_row(db, r, (0, 1)) for r in rows]
    assert jobs.status(samples[:2]) == "仅增减位置不同"
    assert jobs.status(samples[:3]) == "仅类型一致"
    assert jobs.status(samples) == "类型变化"
    assert samples[-1]["types"] == ["Vibe"]
    assert "embedded payload" not in str(jobs.metadata(rows[-1].files[1]))


def test_prefer_most_complete_seed_then_zero_then_lowest_seed():
    names = ["c_1_1.png", "c_1_2.png", "c_2_0.png", "c_2_1.png", "c_3_0.png",
             "c_3_2.png", "c_blank_4.jpg", "d_3_1.png"]
    assert list(jobs.candidate_rows(names))[0][1] == 2
    assert list(jobs.candidate_rows(names + ["c_1_3.png"]))[0][1] == 1
