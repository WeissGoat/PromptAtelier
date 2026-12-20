"""File-level migration safeguards. All fixtures use local temporary directories."""
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from tags_machine_core.web.services.result_index import ResultIndex, image_path_key
from tools import legacy_compare_studio_migrate as migration


def test_absolute_images_only_with_no_directory_scanning(tmp_path):
    outside = tmp_path / "20250102" / "one_task"
    outside.mkdir(parents=True)
    allowed, other = outside / "image.png", outside / "other.png"
    allowed.write_bytes(b"fixture")
    other.write_bytes(b"unrelated")
    registry = tmp_path / "refs.sqlite3"
    index = ResultIndex(roots=[], image_registry=registry)
    with pytest.raises(FileNotFoundError):
        index.resolve_image(allowed)
    assert not registry.exists()
    with closing(sqlite3.connect(registry)) as db, db:
        db.execute("CREATE TABLE images(path_key BLOB PRIMARY KEY) WITHOUT ROWID")
        db.execute("INSERT INTO images VALUES(?)", (image_path_key(allowed.resolve()),))
    assert index.resolve_image(allowed) == allowed.resolve()
    assert index.list_runs() == []
    with pytest.raises(FileNotFoundError):
        index.resolve_image(other)
    with pytest.raises(ValueError):
        image_path_key(Path("image.png"))


def test_artist_reuse_preserves_existing_and_rejects_ambiguous_names(tmp_path, monkeypatch):
    monkeypatch.setattr(migration, "PROJECT", tmp_path / "root")
    artists = [{"id": "first", "name": "Existing", "pinned": True}]
    source = {"artists": artists}
    groups = [{"artist": "existing"}, {"artist": "new"}, {"artist": "new"}]
    mapping, created = migration.make_artist_map(source, groups, "2025")
    assert len(created) == 1 and mapping["existing"] == "first"
    assert artists == [{"id": "first", "name": "Existing", "pinned": True}]
    artists.append({"id": "second", "name": "EXISTING"})
    with pytest.raises(ValueError, match="Ambiguous"):
        migration.make_artist_map(source, groups, "2025")


def test_backup_guard_checks_original_and_backup(tmp_path, monkeypatch):
    dest = tmp_path / "compare_v2"
    copies = tmp_path / "backups"
    monkeypatch.setattr(migration, "WEB", dest)
    monkeypatch.setattr(migration, "BACKUPS", copies)
    migration.write(dest / "index.json", {"experiments": []})
    folder = migration.backup()
    old = migration.check_backup(folder)
    migration.verify_original(folder, old)
    migration.write(dest / "index.json", {"experiments": [], "modified": True})
    with pytest.raises(ValueError, match="changed since backup"):
        migration.verify_original(folder, old)
    migration.write(folder / "compare_v2" / "index.json", {})
    with pytest.raises(ValueError, match="Backup not verified"):
        migration.check_backup(folder)
