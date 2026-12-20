from contextlib import closing
import os
from threading import Event

from tools import legacy_compare_scan as scan


def test_slots_are_not_files_or_cross_seed_pairs():
    names = [f"comm_seed_17_{seed}_{slot}.png" for seed in (100, 101) for slot in range(8)]
    names.extend(f"comm_seed_17_blank_{slot}.jpg" for slot in range(8))
    counts, widths = scan.inventory(names)
    assert widths == {8: 2}
    assert counts["batches"] == 1 and counts["rows"] == 2
    assert counts["cells"] == 16 and counts["pairs"] == 14 and counts["blank"] == 8
    counts, widths = scan.inventory(["a_99_01.png", "a_99_1.jpg", "a_99_3.png",
                                     "a_100_0.png", "b_100_1.png", "c_blank_1.jpg",
                                     "c_blank_2.jpg", "metadata_0.jpg"])
    assert widths == {2: 1}
    assert counts["duplicate_files"] == counts["missing_zero"] == counts["gaps"] == 1
    assert counts["single_rows"] == 2 and counts["blank_only_candidates"] == 1
    assert counts["other"] == 1 and counts["png_rows"] == 1


def test_resume_change_delete_and_failed_enumeration(tmp_path, monkeypatch):
    root = str(tmp_path / "archive")
    day = tmp_path / "archive" / "20250102"
    for name in ("a", "b", "c"):
        folder = day / name
        folder.mkdir(parents=True)
        (folder / "test_88_0.png").touch()
        (folder / "test_88_1.png").touch()
    db_path = tmp_path / "inventory.sqlite3"
    with closing(scan.connect(db_path)) as db:
        scan.initialize(db)
        stop = Event()
        original = scan.list_folder

        def interrupt(path):
            result = original(path)
            if os.path.basename(path):
                stop.set()
            return result

        monkeypatch.setattr(scan, "list_folder", interrupt)
        scan.scan_root(db_path, root, "20250101", stop, False)
        assert db.execute("SELECT count(*) FROM folders").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM days").fetchone()[0] == 0
        monkeypatch.setattr(scan, "list_folder", original)
        stop.clear()
        stats, errors = scan.scan_root(db_path, root, "20250101", stop, False)
        assert not errors and stats["reused"] == 1 and stats["read"] == 2
        assert scan.summarize(db, root, "20250101")["total"]["pairs"] == 3
        (day / "a" / "test_88_2.png").touch()
        stamp = (day / "a").stat().st_mtime + 2
        os.utime(day / "a", (stamp, stamp))
        (day / "b").rename(tmp_path / "removed")
        (day / "new").mkdir()

        def unreadable(path):
            if os.path.basename(path) == "new":
                raise PermissionError("access denied")
            return original(path)

        monkeypatch.setattr(scan, "list_folder", unreadable)
        stats, errors = scan.scan_root(db_path, root, "20250101", stop, False)
        assert errors and stats["removed"] == 0 and stats["read"] == 1
        monkeypatch.setattr(scan, "list_folder", original)
        stats, errors = scan.scan_root(db_path, root, "20250101", stop, False)
        assert not errors and stats["removed"] == 1 and stats["read"] == 1
        summary = scan.summarize(db, root, "20250101")
        assert summary["total"]["pairs"] == 3 and summary["total"]["batches"] == 2
        assert summary["widths"] == {"3": 1, "2": 1}
        stats, errors = scan.scan_root(db_path, root, "20250101", stop, False)
        assert not errors and stats["reused"] == 3 and not stats["read"]
