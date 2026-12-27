from __future__ import annotations

from threading import Event
from unittest.mock import Mock, call, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tags_machine_core.web import __main__ as server


def _local_args(root, *extra):
    return server.build_parser().parse_args([
        "--category-view-root", str(root),
        "--background-refresh", "--refresh-category-view", *extra,
    ])


def test_background_requires_existing_views_and_pool(tmp_path):
    root = tmp_path / "动作改2"
    root.mkdir()
    (root / "category_view_manifest.json").write_text("{}")
    args = _local_args(root)
    assert not server._can_refresh_in_background(args, None)
    node = root / "pn_human" / "one"
    node.mkdir(parents=True)
    (node / "tags.txt").write_text("standing")
    assert not server._can_refresh_in_background(args, None)
    assert server._can_refresh_in_background(_local_args(root, "--skip-clothing-pool"), None)
    clothing = tmp_path / "服装" / "new" / "one"
    clothing.mkdir(parents=True)
    (clothing / "meta.yaml").write_text("kind: clothing")
    assert server._can_refresh_in_background(args, None)
    for flag in ("rebuild", "--category-view-strict", "--refresh-clothing-pool", "--reload"):
        assert not server._can_refresh_in_background(_local_args(root, flag), None)
    assert not server._can_refresh_in_background(
        _local_args(root, "--clothing-pool-dir", str(tmp_path / "empty")), None
    )


def test_warm_start_serves_requests_while_linking_then_refreshes_clothing(tmp_path):
    app = FastAPI()
    app.state.node_pool_service = Mock()
    app.state.node_library_index = Mock()
    app.get("/ready")(lambda: {"ok": True})
    entered, release, done = Event(), Event(), Event()

    def link(*args):
        entered.set()
        return release.wait(5)

    def refreshed(role):
        if role == "clothing":
            done.set()

    app.state.node_library_index.invalidate.side_effect = refreshed
    with (
        patch("tags_machine_core.web.app.create_app", return_value=app),
        patch.object(server, "_refresh_category_view", side_effect=link),
        patch.object(server, "_refresh_clothing_pool", return_value=True) as clothing,
    ):
        factory_result = server._app_with_refresh(_local_args(tmp_path), None)
        with TestClient(factory_result) as client:
            try:
                assert entered.wait(2)
                assert client.get("/ready").json() == {"ok": True}
                clothing.assert_not_called()
            finally:
                release.set()
            assert done.wait(2)
    clothing.assert_called_once()
    for cache in (app.state.node_pool_service, app.state.node_library_index):
        assert cache.invalidate.call_args_list == [call("action"), call("clothing")]


def test_strict_failure_prevents_startup(tmp_path):
    with (
        patch("tags_machine_core.web.category_view.refresh_category_view_at_startup",
              return_value={"ok": False, "error": "bad manifest"}),
        patch.object(server.uvicorn, "run") as run,
        pytest.raises(SystemExit, match="bad manifest"),
    ):
        server.main(["--refresh-category-view", "--category-view-root", str(tmp_path),
                     "--category-view-strict", "--background-refresh"])
    run.assert_not_called()
