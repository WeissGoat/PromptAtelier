import sqlite3
import time
from contextlib import closing

import pytest

from tags_machine_core.compose_contracts.history import ContractHistory
from tags_machine_core.compose_contracts.store import ContractConflictError, ContractStore
from tags_machine_core.compose_contracts.service import ContractService
from tests.test_compose_contracts import CONTRACT, make_design_root


def test_version_index_reopens_without_querying_and_invalidates_on_write(tmp_path, monkeypatch):
    store = ContractStore(tmp_path / "contracts")
    database = tmp_path / ".web" / "history.sqlite3"
    history = ContractHistory(store, database)
    history.record("demo", CONTRACT, "web")
    key = ("demo", "f01b", "old-hash", "run", "a.png", 1, 2)
    submitted = {"prompts": {"positive": "1girl, looking back"}}
    history.record_image_submissions([(key, submitted)])
    lookup = history.version_key("f01b", "1girl, looking back", "", "portrait")
    assert history.restored_versions("demo") == {lookup: {"old-hash"}}
    index, = (database.parent / "contract-versions-v1").glob("*.json")
    assert "looking back" not in index.read_text(encoding="utf-8")
    restarted = ContractHistory(store, database)
    with monkeypatch.context() as mp:
        mp.setattr(restarted, "_read_restored_versions", lambda _: pytest.fail("database scanned on reopen"))
        assert restarted.restored_versions("demo") == {lookup: {"old-hash"}}
    history.record_image_submissions([(("demo", "f01b", "new-hash", *key[3:]), submitted)])
    assert restarted.restored_versions("demo") == {lookup: {"old-hash", "new-hash"}}
    index.write_text("bad cache", encoding="utf-8")
    assert ContractHistory(store, database).restored_versions("demo") == {lookup: {"old-hash", "new-hash"}}


def test_external_web_conflict_restart_and_deduplication(tmp_path):
    store = ContractStore(tmp_path / "contracts")
    store.write("demo", CONTRACT, create=True)
    database = tmp_path / ".web" / "history.sqlite3"
    history = store.history = ContractHistory(store, database)
    history.scan(initial=True)
    path = store.path_for("demo")
    path.write_text("invalid markdown", encoding="utf-8")
    history.scan()
    history.scan()
    opened = store.read("demo")
    path.write_text("another external edit", encoding="utf-8")
    with pytest.raises(ContractConflictError):
        store.write("demo", "stale draft", expected_hash=opened.hash)
    store.write("demo", CONTRACT, expected_hash=store.read("demo").hash)
    history.scan()
    history.scan()
    ContractHistory(store, database).scan(initial=True)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT source,markdown FROM revisions ORDER BY revision").fetchall() == [
            ("baseline", CONTRACT), ("external", "invalid markdown"),
            ("external", "another external edit"), ("web", CONTRACT),
        ]


def test_import_preview_matches_save_and_is_read_only(tmp_path):
    service = ContractService(root=tmp_path / "contracts", design_root=make_design_root(tmp_path))
    original = service.store.write("demo", CONTRACT, create=True)
    raw = "## f02 New frame\nsource: custom\n\n```positive\n1girl\n```"
    preview = service.preview_import("demo", raw, original.hash)
    changes = {row["label"]: row for row in preview["changes"]}
    assert changes["f01"]["after"] == changes["f01b"]["after"] == ""
    assert changes["f02"]["before"] == ""
    assert service.store.read("demo").hash == original.hash
    service.import_frames("demo", raw, expected_hash=original.hash)
    assert changes["f02"]["after"] in service.store.read("demo").text
    with pytest.raises(ContractConflictError):
        service.preview_import("demo", raw, original.hash)

def test_backend_lifecycle_archives_without_page_or_api_requests(tmp_path):
    import yaml
    from fastapi.testclient import TestClient
    from tags_machine_core.web import create_app

    root = tmp_path / "contracts"
    original = ContractStore(root).write("demo", CONTRACT, create=True)
    output = tmp_path / "out"
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump({
        "legacy": {"tags_machine_root": str(tmp_path), "design_root": str(make_design_root(tmp_path))},
        "contract": {"root": str(root)},
        "runtime": {"output_dir": str(output), "cache_dir": str(tmp_path / "cache")},
    }), encoding="utf-8")
    app = create_app(config_path=config, style_lab_dir=tmp_path / "stylelab")
    history = app.state.contract_service.store.history
    with TestClient(app):
        original.path.write_text("external edit", encoding="utf-8")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with closing(sqlite3.connect(history.database)) as db:
                latest = db.execute("SELECT markdown FROM revisions ORDER BY revision DESC LIMIT 1").fetchone()
            if latest == ("external edit",):
                break
            time.sleep(0.1)
        assert latest == ("external edit",)
    assert not history.thread.is_alive()
