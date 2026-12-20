import tempfile
from pathlib import Path
from unittest import TestCase

import yaml
from fastapi.testclient import TestClient

from tags_machine_core.web import create_app


class WebNodePoolTest(TestCase):
    def _node(self, root: Path, name: str, classify: dict | None = None) -> Path:
        path = root / name
        path.mkdir(parents=True)
        (path / "meta.yaml").write_text(
            yaml.safe_dump({
                "schema": "tags-machine-core.node/v1",
                "kind": "action",
                "id": name,
                "name": name,
                "prompt": {
                    "positive": [{"text": f"{name}, standing"}],
                    "negative": [],
                },
            }, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        if classify is not None:
            (path / "classify.yaml").write_text(
                yaml.safe_dump(classify, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        return path

    def _client(self, root: Path, collection_file: Path) -> TestClient:
        config = root / "local.yaml"
        config.write_text(yaml.safe_dump({
            "legacy": {"tags_machine_root": str(root), "design_root": str(root / "design")},
            "web": {"project_requires": [str(collection_file)]},
        }, allow_unicode=True, sort_keys=False), encoding="utf-8")
        return TestClient(create_app(config_path=config))

    def test_scan_filters_and_pages_action_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actions = root / "design" / "动作改2"
            foot = self._node(actions, "foot_action", {
                "phase": "core", "species": "human", "cast": "1boy1girl",
                "domain": ["foot"], "subtype": {"foot": ["sole_focus"]},
                "pose": [], "environment": [], "tone": "normal", "flags": [],
                "clothing": "clothed",
            })
            self._node(actions, "mouth_action", {
                "phase": "core", "species": "human", "cast": "1boy1girl",
                "domain": ["mouth"], "subtype": {"mouth": ["oral"]},
                "pose": [], "environment": [], "tone": "normal", "flags": [],
                "clothing": "nude",
            })
            collections = root / "collections.yaml"
            collections.write_text(yaml.safe_dump({
                "collections": {"actions": {"all_actions": [str(actions)]}},
            }, allow_unicode=True, sort_keys=False), encoding="utf-8")
            client = self._client(root, collections)

            response = client.post("/api/node-pools/scan", json={
                "role": "action",
                "spec": {
                    "source": {"type": "collection", "value": "all_actions"},
                    "filters": {"classify": {"domain": ["foot"], "subtype": ["sole_focus"]}},
                },
                "limit": 1,
            })

            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual(data["total"], 1)
            self.assertEqual(data["items"][0]["ref"], str(foot.resolve()))
            self.assertEqual(data["stats"]["classify_mismatch"], 1)
            self.assertIn("sole_focus", data["facets"]["subtype"])

    def test_catalog_keeps_nested_groups_and_previews_and_list_refreshes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actions = root / "design" / "动作改2"
            self._node(actions, "one")
            nested = self._node(actions / "group" / "sub", "one")
            (nested / "cover.JPG").write_bytes(b"preview")
            (actions / "empty").mkdir()
            collections = root / "collections.yaml"
            collections.write_text("{}", encoding="utf-8")
            client = self._client(root, collections)

            catalog = client.get("/api/node-pools/catalog", params={"role": "action"}).json()
            self.assertEqual(
                {node["relative"]: node["has_preview"] for node in catalog["nodes"]},
                {"one": False, "group/sub/one": True},
            )
            self.assertIn(str(nested.resolve()), {node["ref"] for node in catalog["nodes"]})
            self.assertEqual(client.get("/api/node-pools/catalog?role=bogus").status_code, 400)
            data = {"role": "action", "spec": {"source": {"type": "folder", "value": "group/sub"}}}
            self.assertEqual(client.post("/api/node-pools/list-all", json=data).json()["total"], 1)
            self._node(nested.parent, "two")
            self.assertEqual(len(client.get("/api/node-pools/catalog?role=action").json()["nodes"]), 2)
            self.assertEqual(len(client.get("/api/node-pools/catalog?role=action&refresh=true").json()["nodes"]), 3)
            refreshed = client.post("/api/node-pools/list-all", json={**data, "refresh": True}).json()
            self.assertEqual(refreshed["total"], 2)
            self.assertEqual(refreshed["warnings"], [])
            self.assertEqual(refreshed["facets"], {})

    def test_sample_returns_full_nodes_without_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actions = root / "design" / "动作改2"
            self._node(actions, "a")
            self._node(actions, "b")
            collections = root / "collections.yaml"
            collections.write_text(yaml.safe_dump({"collections": {}}, sort_keys=False), encoding="utf-8")
            client = self._client(root, collections)

            response = client.post("/api/node-pools/sample", json={
                "role": "action",
                "spec": {"source": {"type": "folder", "value": "."}},
                "count": 2,
            })

            self.assertEqual(response.status_code, 200, response.text)
            items = response.json()["items"]
            self.assertEqual(len(items), 2)
            self.assertEqual(len({item["candidate"]["ref"] for item in items}), 2)
            self.assertTrue(all(item["node"]["kind"] == "action" for item in items))
            self.assertTrue(all("动作改2/" not in item["candidate"]["relative"] for item in items))

    def test_direct_folder_rejects_absolute_and_escaped_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actions = root / "design" / "动作改2"
            actions.mkdir(parents=True)
            collections = root / "collections.yaml"
            collections.write_text(yaml.safe_dump({"collections": {}}, sort_keys=False), encoding="utf-8")
            client = self._client(root, collections)

            absolute = client.post("/api/node-pools/scan", json={
                "role": "action",
                "spec": {"source": {"type": "folder", "value": str(actions)}},
            })
            escaped = client.post("/api/node-pools/scan", json={
                "role": "action",
                "spec": {"source": {"type": "glob", "value": "../角色/*"}},
            })

            self.assertEqual(absolute.status_code, 400)
            self.assertIn("相对 action 根目录", absolute.json()["error"]["message"])
            self.assertEqual(escaped.status_code, 400)
            self.assertIn("位于 action 根目录内", escaped.json()["error"]["message"])

    def test_collection_endpoint_uses_project_requires(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "design").mkdir()
            collections = root / "collections.yaml"
            collections.write_text(yaml.safe_dump({
                "collections": {"actions": {"foot": ["动作改2/foot"]}},
            }, allow_unicode=True, sort_keys=False), encoding="utf-8")
            client = self._client(root, collections)

            response = client.get("/api/node-pools/collections", params={"role": "action"})

            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["items"], [{"name": "foot", "item_count": 1}])

    def test_scan_clothing_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clothings = root / "design" / "服装"
            self._node(clothings, "school_uniform")
            self._node(clothings, "swimsuit")
            collections = root / "collections.yaml"
            collections.write_text("{}", encoding="utf-8")
            client = self._client(root, collections)

            response = client.post(
                "/api/node-pools/scan",
                json={"role": "clothing", "spec": {"source": {"type": "folder", "value": "."}}},
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["total"], 2)


class WebNodePoolSelectionTest(WebNodePoolTest):
    def test_selection_limits_scan_sample_and_sequential_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actions = root / "design" / "动作改2"
            a, b, c = (self._node(actions, name) for name in ("a", "b", "c"))
            collections = root / "collections.yaml"
            collections.write_text(yaml.safe_dump({"collections": {}}, sort_keys=False), encoding="utf-8")
            client = self._client(root, collections)
            spec = {
                "source": {"type": "folder", "value": "."},
                "selection": {"refs": [str(c), str(a), str(root / "gone")]},
            }

            listed = client.post("/api/node-pools/list-all", json={"role": "action", "spec": spec})
            self.assertEqual(listed.status_code, 200, listed.text)
            # 顺序按组内原次序，不按勾选次序。
            self.assertEqual([item["name"] for item in listed.json()["items"]], ["a", "c"])
            self.assertEqual(listed.json()["stats"]["unselected"], 1)
            self.assertEqual(listed.json()["stats"]["selection_missing"], 1)

            sampled = client.post("/api/node-pools/sample", json={"role": "action", "spec": spec, "count": 6})
            self.assertEqual(sampled.status_code, 200, sampled.text)
            self.assertEqual({item["candidate"]["name"] for item in sampled.json()["items"]}, {"a", "c"})

            unselected = client.post("/api/node-pools/scan", json={"role": "action", "spec": {"source": spec["source"]}})
            self.assertEqual(unselected.json()["total"], 3)
            self.assertNotIn(str(b.resolve()), [item["candidate"]["ref"] for item in sampled.json()["items"]])
