from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from unittest import TestCase

from fastapi.testclient import TestClient
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from tags_machine_core.contracts import GenerationResult, GeneratedImage, RenderRequest
from tags_machine_core.execution import _hydrate_reference_images
from tags_machine_core.web import create_app
from tags_machine_core.web.services.compare_v2 import apply_tag_diff, resolve_cell_effective
from tags_machine_core.web.services.job_manager import JobManager


def test_seed_offset_preserves_large_source_seed():
    case = {"template": {"model": "nai-diffusion-5-full", "seed": 6_193_685_524}}
    result = resolve_cell_effective(case, {"paramOverrides": {"seedOffset": 2}})
    assert result["effectiveParams"]["seed"] == 6_193_685_526


def _make_png(
    path: Path,
    *,
    prompt: str = "masterpiece, 1girl, shiny skin, bokeh",
    seed: int = 123456,
    scale: float = 6.0,
    cfg_rescale: float = 0.7,
    artist: str | None = None,
    character: str | None = None,
    vibe_imgs: list[str] | None = None,
    vibe_strengths: list[float] | None = None,
    vibe_ie: list[float] | None = None,
    core_nodes: list[dict] | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    png_info = PngInfo()
    comment: dict = {
        "prompt": prompt,
        "negative_prompt": "lowres, bad anatomy",
        "seed": seed,
        "steps": 28,
        "scale": scale,
        "cfg_rescale": cfg_rescale,
        "sampler": "k_euler_ancestral",
        "noise_schedule": "karras",
        "width": 64,
        "height": 64,
    }
    if vibe_imgs is not None:
        comment["reference_image_multiple"] = vibe_imgs
    if vibe_strengths is not None:
        comment["reference_strength_multiple"] = vibe_strengths
    if vibe_ie is not None:
        comment["reference_information_extracted_multiple"] = vibe_ie

    png_info.add_text("Comment", json.dumps(comment))
    png_info.add_text("Source", "NovelAI Diffusion V4.5 4BDE2A90")
    if artist:
        png_info.add_text("artist", artist)
    if character:
        png_info.add_text("character", character)
    if core_nodes:
        png_info.add_text(
            "tags_machine_core",
            json.dumps({"schema": "tags-machine-core.png-info/v1", "nodes": core_nodes}),
        )

    Image.new("RGB", (64, 64), "white").save(path, format="PNG", pnginfo=png_info)
    return path


class ExecutionVibeHydrationTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src_png = _make_png(
            self.root / "source.png",
            vibe_imgs=["img_a_b64", "img_b_b64"],
            vibe_strengths=[0.15, 0.25],
            vibe_ie=[1.0, 0.9],
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_vibe_off_skips_hydration(self):
        req = RenderRequest(
            backend="novelai",
            prompt="1girl",
            params={
                "source_image_path": str(self.src_png),
                "reference_image_multiple": ["stale_img"],
                "reference_strength_multiple": [0.2],
                "vibe_override": {"mode": "off"},
            },
        )
        hydrated = _hydrate_reference_images(req)
        self.assertNotIn("reference_image_multiple", hydrated.params)
        self.assertNotIn("reference_strength_multiple", hydrated.params)
        self.assertNotIn("vibe_override", hydrated.params)

    def test_vibe_adjust_source_broadcasts_strength_and_ie(self):
        req = RenderRequest(
            backend="novelai",
            prompt="1girl",
            params={
                "source_image_path": str(self.src_png),
                "vibe_override": {
                    "mode": "adjust_source",
                    "strengths": [0.4],
                    "info_extracted": [0.75],
                },
            },
        )
        hydrated = _hydrate_reference_images(req)
        self.assertEqual(hydrated.params["reference_image_multiple"], ["img_a_b64", "img_b_b64"])
        self.assertEqual(hydrated.params["reference_strength_multiple"], [0.4, 0.4])
        self.assertEqual(hydrated.params["reference_information_extracted_multiple"], [0.75, 0.75])

    def test_vibe_inherit_preserves_source(self):
        req = RenderRequest(
            backend="novelai",
            prompt="1girl",
            params={"source_image_path": str(self.src_png)},
        )
        hydrated = _hydrate_reference_images(req)
        self.assertEqual(hydrated.params["reference_image_multiple"], ["img_a_b64", "img_b_b64"])
        self.assertEqual(hydrated.params["reference_strength_multiple"], [0.15, 0.25])

    def test_vibe_relative_scale_delta_artist_and_image_vibe(self):
        # 1. Relative scale/delta on source strengths [0.15, 0.25] -> *2 + 0.1 = [0.4, 0.6]
        req_rel = RenderRequest(
            backend="novelai",
            prompt="1girl",
            params={
                "source_image_path": str(self.src_png),
                "vibe_override": {"mode": "adjust_source", "strengthScale": 2.0, "strengthDelta": 0.1},
            },
        )
        hyd_rel = _hydrate_reference_images(req_rel)
        self.assertEqual(hyd_rel.params["reference_strength_multiple"], [0.4, 0.6])

        # 2. artist_vibe loading from temp design_root/画风/<ref>/tags.txt
        design_root = self.root / "design"
        artist_dir = design_root / "画风" / "ref_artist"
        artist_dir.mkdir(parents=True, exist_ok=True)
        (artist_dir / "tags.txt").write_text(
            "artist_tag\n=\ngen_param," + json.dumps({
                "reference_image_multiple": ["artist_vibe_b64"],
                "reference_strength_multiple": [0.35],
                "reference_information_extracted_multiple": [0.9],
            }),
            encoding="utf-8",
        )
        req_art = RenderRequest(
            backend="novelai",
            prompt="1girl",
            params={
                "source_image_path": str(self.src_png),
                "vibe_override": {"mode": "artist_vibe", "artistRef": "画风/ref_artist", "strengthScale": 0.5},
            },
        )
        hyd_art = _hydrate_reference_images(req_art, design_root=design_root)
        self.assertEqual(hyd_art.params["reference_image_multiple"], ["artist_vibe_b64"])
        self.assertEqual(hyd_art.params["reference_strength_multiple"], [0.175])
        self.assertEqual(hyd_art.params["reference_information_extracted_multiple"], [0.9])

        # 3. image_vibe loading local PNG bytes -> base64
        ref_png = _make_png(self.root / "mood_vibe.png", prompt="mood")
        req_img = RenderRequest(
            backend="novelai",
            prompt="1girl",
            params={
                "source_image_path": str(self.src_png),
                "vibe_override": {"mode": "image_vibe", "paths": [str(ref_png)], "strengths": [0.45], "infoExtracted": [0.8]},
            },
        )
        hyd_img = _hydrate_reference_images(req_img)
        self.assertEqual(len(hyd_img.params["reference_image_multiple"]), 1)
        self.assertNotEqual(hyd_img.params["reference_image_multiple"][0], "img_a_b64")
        self.assertEqual(hyd_img.params["reference_strength_multiple"], [0.45])
        self.assertEqual(hyd_img.params["reference_information_extracted_multiple"], [0.8])


class CompareV2ApiTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.v2_dir = self.root / "compare_v2"
        self.legacy_file = self.root / ".compare_workspace_autosave.json"

        def mock_executor(request: RenderRequest, options: dict) -> GenerationResult:
            out_dir = Path(options.get("output_dir") or self.root / "gen")
            out_dir.mkdir(parents=True, exist_ok=True)
            img_path = out_dir / f"gen_{request.seed or 0}_{len(list(out_dir.glob('*.png')))}.png"
            _make_png(img_path, prompt=request.prompt, seed=request.seed or 1)
            return GenerationResult(
                backend="novelai",
                images=[
                    GeneratedImage(
                        path=img_path,
                        filename=img_path.name,
                        meta={"seed": request.seed or 1},
                    )
                ],
            )

        self.app = create_app(
            job_manager=JobManager(persist_dir=self.root / "jobs", persist_names={"compare-batch"}),
            compare_v2_dir=self.v2_dir,
            generation_executor=mock_executor,
        )
        self.app.state.compare_v2_store.legacy_path = self.legacy_file
        self.client = TestClient(self.app)

    def tearDown(self):
        # The first GET can schedule a similarity write after the response returns.
        store = self.app.state.compare_v2_store
        deadline = time.monotonic() + 5
        while True:
            with store._backfill_lock:
                if not store._backfill_active:
                    break
            if time.monotonic() >= deadline:
                self.fail("Compare similarity worker still writing to temporary workspace")
            time.sleep(0.01)
        self.tmp.cleanup()

    def test_large_experiment_paging_routes(self):
        from unittest.mock import patch
        from tags_machine_core.web.services import compare_v2_rows

        store = self.app.state.compare_v2_store
        aid = store.create_artist("paging")["id"]
        with patch.object(compare_v2_rows, "PAGE_THRESHOLD", 2):
            exp = store.create_experiment(aid, "large", cases=[
                dict(id=f"c{i}", name=f"row {i}", template={"seed": i, "prompt": "sky"})
                for i in range(5)
            ])
        eid, vid = exp["id"], exp["variants"][0]["id"]
        url = f"/api/compare/v2/experiments/{eid}"
        self.assertEqual(self.client.get(url + "?limit=101").status_code, 400)
        self.assertEqual(len(self.client.get(url).json()["cases"]), 5)
        result = self.client.get(url, params={"limit": 2, "offset": 2}).json()
        self.assertEqual(result["page"]["ids"], ["c2", "c3"])
        self.assertEqual(result["page"]["columns"][vid]["runnable"], 5)
        self.assertEqual(self.client.get(url + "?limit=2&q=row%204").json()["page"]["ids"], ["c4"])
        self.assertEqual(self.client.patch(url + f"/cells/c4/{vid}", json={"rating": "pass"}).status_code, 200)
        self.assertEqual(self.client.patch(url + f"/cells/gone/{vid}", json={"rating": "star"}).status_code, 404)
        result["description"] = "edit"
        stored = self.client.put(url, json=result).json()
        self.assertEqual(stored["page"]["columns"][vid]["passCount"], 1)
        query = {"experiment_id": eid, "limit": 1, "item_limit": 1, "item_offset": 4}
        groups = self.client.get(f"/api/compare/v2/artists/{aid}/diff-groups", params=query).json()
        self.assertEqual(groups["totalGroups"], 1)
        self.assertEqual(groups["groups"][0]["items"][0]["caseId"], "c4")

    def test_review_flag_survives_saves_without_touching_experiment_and_is_reversible(self):
        store = self.app.state.compare_v2_store
        artist = store.create_artist("artist")
        exp = store.create_experiment(artist["id"], "review")
        exp_id = exp["id"]
        url = f"/api/compare/v2/experiments/{exp_id}/review"
        original = store.get_index()["experiments"]
        self.assertEqual(self.client.put(url, json={"reviewed": "false"}).status_code, 400)
        for _ in range(2):
            self.assertEqual(self.client.put(url, json={"reviewed": True}).status_code, 200)
        index = self.client.get("/api/compare/v2/index").json()
        self.assertEqual(index["reviewedExperimentIds"], [exp_id])
        self.assertEqual(index["experiments"], original)
        self.assertEqual(store.get_experiment(exp_id), exp)
        store.save_experiment(exp_id, {"name": "renamed"})
        self.assertEqual(store.get_index()["reviewedExperimentIds"], [exp_id])
        self.assertEqual(self.client.put(url, json={"reviewed": False}).status_code, 200)
        self.assertEqual(store.get_index()["reviewedExperimentIds"], [])
        store.set_experiment_reviewed(exp_id, True)
        store.delete_experiment(exp_id)
        self.assertEqual(store.get_index()["reviewedExperimentIds"], [])
        self.assertEqual(self.client.put(url, json={"reviewed": True}).status_code, 404)

    def test_experiment_tags_aggregate_and_backfill_without_reordering(self):
        store = self.app.state.compare_v2_store
        artist = store.create_artist("artist")
        template = {"prompt": "a", "negative": "b", "scale": 5, "vibeSummary": {"count": 1, "strengths": [0.5]}}
        exp = store.create_experiment(
            artist["id"], "mixed", cases=[{"id": "c", "template": template}],
            variants=[
                {"id": "base", "role": "baseline"},
                {"id": "a", "role": "variant", "negativeDiff": {"removed": ["b"]}},
                {"id": "b", "role": "variant", "paramOverrides": {"scale": {"mode": "set", "value": 6}},
                 "vibeOverride": {"mode": "off"}},
            ],
        )
        store.create_experiment(
            artist["id"], "draft",
            variants=[{"id": "v", "role": "variant", "paramOverrides": {"steps": 24}, "vibeOverride": {"mode": "inherit"}}],
        )
        original = store.get_index()["experiments"]
        self.assertEqual(original[0]["experimentTags"], ["prompt", "params", "vibe"])
        self.assertEqual(original[1]["experimentTags"], ["params"])
        index = json.loads(store.index_path.read_text(encoding="utf-8"))
        del index["experiments"][0]["experimentTags"]
        store.index_path.write_text(json.dumps(index), encoding="utf-8")
        self.assertEqual(self.client.get("/api/compare/v2/index").json()["experiments"], original)
        self.assertEqual(json.loads(store.index_path.read_text(encoding="utf-8"))["experiments"], original)
        self.assertEqual(store.get_experiment(exp["id"])["updatedAt"], exp["updatedAt"])

    def test_experiment_tags_ignore_unchanged_values_and_include_cell_overrides(self):
        store = self.app.state.compare_v2_store
        artist = store.create_artist("artist")
        exp = store.create_experiment(
            artist["id"], "unchanged", cases=[{"id": "c", "template": {"prompt": "one", "steps": 28}}],
            variants=[{"id": "v", "role": "variant", "paramOverrides": {"steps": 28},
                       "promptDiff": {"removed": ["missing"]}, "importedVibeSignature": {"count": 0}}],
        )
        self.assertEqual(store.get_index()["experiments"][0]["experimentTags"], [])
        store.patch_cell(exp["id"], "c", "v", {"cellOverride": {"prompt": "two", "seed": 42}})
        self.assertEqual(store.get_index()["experiments"][0]["experimentTags"], ["prompt", "params"])

    def test_image_meta_inspect_extracts_artist_and_vibe(self):
        png_a = _make_png(
            self.root / "legacy_art.png",
            artist="动画_电影感_nai4_改2",
            character="akemi_homura",
            vibe_imgs=["aaa", "bbb"],
            vibe_strengths=[0.15, 0.2],
        )
        resp = self.client.post("/api/image-meta/inspect", json={"path": str(png_a)})
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["artist"], "动画_电影感_nai4_改2")
        self.assertEqual(data["character"], "akemi_homura")
        self.assertEqual(data["vibe_summary"]["count"], 2)
        self.assertEqual(data["vibe_summary"]["strengths"], [0.15, 0.2])
        self.assertEqual(data["cfg_rescale"], 0.7)

        png_b = _make_png(
            self.root / "core_art.png",
            core_nodes=[{"role": "artist", "id": "artist_core_v5", "kind": "artist", "ref": "画风/artist_core_v5"}],
        )
        resp_b = self.client.post("/api/image-meta/inspect", json={"path": str(png_b)})
        self.assertEqual(resp_b.status_code, 200)
        self.assertEqual(resp_b.json()["artist"], "artist_core_v5")

    def test_legacy_backup_and_migration_computes_actual_diff(self):
        src1 = _make_png(
            self.root / "src1.png",
            prompt="masterpiece, 1girl, shiny skin",
            artist="artist_migrated",
            vibe_imgs=["v1"],
            vibe_strengths=[0.15],
        )
        src2 = _make_png(
            self.root / "src2.png",
            prompt="masterpiece, 1girl",
            artist="artist_migrated",
        )
        legacy_payload = {
            "schema": "promptatelier.compare-workspace/v1",
            "template": {"prompt": "masterpiece, 1girl, shiny skin", "seed": 111},
            "rounds": [
                {
                    "id": "r1",
                    "name": "Round 1",
                    "basePrompt": "masterpiece, 1girl, shiny skin",
                    "template": {
                        "prompt": "masterpiece, 1girl, shiny skin",
                        "negative": "lowres",
                        "seed": 111,
                        "width": 64,
                        "height": 64,
                        "steps": 28,
                        "scale": 6.0,
                        "sourceImage": {"filename": "src1.png", "sourcePath": str(src1)},
                    },
                    "variants": [
                        {
                            "id": "v1",
                            "name": "对照组",
                            "prompt": "masterpiece, 1girl, shiny skin",
                            "diff": {"added": [], "removed": []},
                            "status": "succeeded",
                            "resultImage": {"path": str(src1), "seed": 111},
                        },
                        {
                            "id": "v2",
                            "name": "去高光",
                            "prompt": "masterpiece, 1girl",
                            "diff": {"added": [], "removed": ["shiny skin", "bokeh"]},
                            "inheritedDiff": {"added": [], "removed": ["shiny skin", "bokeh"]},
                            "status": "succeeded",
                            "resultImage": {"path": str(src1), "seed": 111},
                        },
                    ],
                },
                {
                    "id": "r2",
                    "name": "Round 2",
                    "basePrompt": "masterpiece, 1girl",
                    "template": {
                        "prompt": "masterpiece, 1girl",
                        "negative": "lowres",
                        "seed": 222,
                        "width": 64,
                        "height": 64,
                        "steps": 28,
                        "scale": 6.0,
                        "sourceImage": {"filename": "src2.png", "sourcePath": str(src2)},
                    },
                    "variants": [
                        {
                            "id": "v3",
                            "name": "对照组",
                            "prompt": "masterpiece, 1girl",
                            "diff": {"added": [], "removed": []},
                            "status": "idle",
                        },
                        {
                            "id": "v4",
                            "name": "去高光",
                            "prompt": "masterpiece, 1girl",
                            "diff": {"added": [], "removed": []},
                            "inheritedDiff": {"added": [], "removed": ["shiny skin", "bokeh"]},
                            "status": "idle",
                        },
                    ],
                },
            ],
        }
        original_text = json.dumps(legacy_payload, ensure_ascii=False)
        self.legacy_file.write_text(original_text, encoding="utf-8")

        resp = self.client.post("/api/compare/v2/migrate-legacy")
        self.assertEqual(resp.status_code, 200, resp.text)
        res = resp.json()
        self.assertTrue(Path(res["backup_path"]).is_file())
        self.assertEqual(self.legacy_file.read_text(encoding="utf-8"), original_text)
        self.assertEqual(res["artists_created"], 1)
        self.assertEqual(res["cases_migrated"], 2)
        self.assertEqual(res["images_preserved"], 2)

        idx = self.client.get("/api/compare/v2/index").json()
        self.assertTrue(idx["legacy_migrated"])
        self.assertEqual(idx["artists"][0]["name"], "artist_migrated")

        exp_id = idx["experiments"][0]["id"]
        exp = self.client.get(f"/api/compare/v2/experiments/{exp_id}").json()
        var_remove = next(v for v in exp["variants"] if v["role"] == "variant")
        case1, case2 = exp["cases"][0], exp["cases"][1]

        # Case 1 only had shiny skin (not bokeh), so actualDiff only removes shiny skin!
        c1_cell = exp["cells"][case1["id"]][var_remove["id"]]
        self.assertEqual(c1_cell["actualDiff"]["promptRemoved"], ["shiny skin"])
        self.assertFalse(c1_cell["isNoOp"])

        # Case 2 had neither shiny skin nor bokeh -> actualDiff is empty -> isNoOp=True!
        c2_cell = exp["cells"][case2["id"]][var_remove["id"]]
        self.assertEqual(c2_cell["actualDiff"]["promptRemoved"], [])
        self.assertTrue(c2_cell["isNoOp"])

    def test_scan_and_import_external_folder_and_diff_aggregation(self):
        ext_root = self.root / "ext_vibe_compare"
        sub1 = ext_root / "case_001"
        sub2 = ext_root / "case_002"
        _make_png(sub1 / "img_0.png", seed=101, artist="vibe_artist", vibe_imgs=["a", "b"], vibe_strengths=[0.15, 0.15])
        _make_png(sub1 / "img_1.png", artist="vibe_artist", vibe_imgs=["c", "b", "a"], vibe_strengths=[0.15, 0.15, 0.15])
        _make_png(sub1 / "img_2.png", artist="vibe_artist", vibe_imgs=["a"], vibe_strengths=[0.2])
        _make_png(sub2 / "img_0.png", seed=102, artist="vibe_artist", vibe_imgs=["a", "b"], vibe_strengths=[0.15, 0.15])
        _make_png(sub2 / "img_1.png", artist="vibe_artist", vibe_imgs=["c", "b", "a"], vibe_strengths=[0.15, 0.15, 0.15])

        scan = self.client.post("/api/compare/v2/import-folder/scan", json={"path": str(ext_root)}).json()
        self.assertEqual(scan["mode"], "multi_folder")
        self.assertEqual(scan["total_case_dirs"], 2)
        self.assertEqual(scan["artists"][0]["name"], "vibe_artist")
        self.assertEqual(len(scan["variant_signatures"]), 3)

        commit = self.client.post(
            "/api/compare/v2/import-folder/commit",
            json={"path": str(ext_root), "artistMode": "auto_split"},
        ).json()
        self.assertEqual(len(commit["experiments"]), 1)
        exp_id = commit["experiments"][0]["id"]
        artist_id = commit["experiments"][0]["artistId"]

        # Verify ResultIndex now serves imported images
        img_resp = self.client.get("/api/results/image", params={"path": str((sub1 / "img_1.png").resolve())})
        self.assertEqual(img_resp.status_code, 200)

        # Verify Artist-wide diff aggregation
        agg = self.client.get(f"/api/compare/v2/artists/{artist_id}/diff-groups").json()
        self.assertGreaterEqual(len(agg["groups"]), 3)

        # Verify Experiment reload & cell rating
        exp = self.client.get(f"/api/compare/v2/experiments/{exp_id}").json()
        cid = exp["cases"][0]["id"]
        vid = exp["variants"][1]["id"]
        patch_resp = self.client.patch(
            f"/api/compare/v2/experiments/{exp_id}/cells/{cid}/{vid}",
            json={"rating": "star"},
        )
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.json()["rating"], "star")

        # Append a second external folder into the same experiment: reuses matching variants & deduplicates
        ext_root2 = self.root / "ext_vibe_compare_2"
        sub3 = ext_root2 / "case_003"
        _make_png(sub3 / "img_0.png", seed=103, artist="vibe_artist", vibe_imgs=["a", "b"], vibe_strengths=[0.15, 0.15])
        _make_png(sub3 / "img_1.png", artist="vibe_artist", vibe_imgs=["c", "b", "a"], vibe_strengths=[0.15, 0.15, 0.15])
        _make_png(sub3 / "img_2.png", artist="vibe_artist", vibe_imgs=["a"], vibe_strengths=[0.35])

        append_res = self.client.post(
            "/api/compare/v2/import-folder/commit",
            json={"path": str(ext_root2), "artistMode": "auto_split", "targetExperimentId": exp_id},
        ).json()
        self.assertEqual(append_res["appended_cases"], 1)
        self.assertEqual(append_res["skipped_duplicates"], 0)
        self.assertEqual(append_res["new_variants"], 1)

        # Re-appending the same folder skips duplicates
        dup_res = self.client.post(
            "/api/compare/v2/import-folder/commit",
            json={"path": str(ext_root2), "artistMode": "auto_split", "targetExperimentId": exp_id},
        ).json()
        self.assertEqual(dup_res["appended_cases"], 0)
        self.assertEqual(dup_res["skipped_duplicates"], 1)

        exp_after = self.client.get(f"/api/compare/v2/experiments/{exp_id}").json()
        self.assertEqual(len(exp_after["cases"]), 3)
        self.assertEqual(len(exp_after["variants"]), 4)

    def test_background_batch_run_completes_and_persists(self):
        artist = self.client.post("/api/compare/v2/artists", json={"name": "batch_artist"}).json()
        exp = self.client.post(
            "/api/compare/v2/experiments",
            json={"artistId": artist["id"], "name": "CFG Test"},
        ).json()
        src = _make_png(self.root / "batch_src.png", artist="batch_artist", scale=6.0)
        exp["cases"] = [
            {
                "id": "c1",
                "name": "batch_src",
                "artist": "batch_artist",
                "template": {
                    "prompt": "1girl, solo",
                    "negative": "lowres",
                    "seed": 42,
                    "width": 64,
                    "height": 64,
                    "steps": 28,
                    "scale": 6.0,
                    "sampler": "k_euler",
                    "model": "nai-diffusion-4-5-full",
                    "sourceImage": {"filename": "batch_src.png", "sourcePath": str(src)},
                },
            }
        ]
        exp["variants"].append(
            {
                "id": "v_cfg5",
                "name": "CFG 5.0",
                "role": "variant",
                "order": 1,
                "visible": True,
                "paramOverrides": {"scale": {"mode": "set", "value": 5.0}},
                "vibeOverride": {"mode": "off"},
            }
        )
        self.client.put(f"/api/compare/v2/experiments/{exp['id']}", json=exp)

        run_resp = self.client.post(f"/api/compare/v2/experiments/{exp['id']}/run", json={})
        self.assertEqual(run_resp.status_code, 200, run_resp.text)
        job_id = run_resp.json()["id"]

        for _ in range(40):
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.05)

        self.assertEqual(job["status"], "succeeded")
        updated_exp = self.client.get(f"/api/compare/v2/experiments/{exp['id']}").json()
        self.assertEqual(updated_exp["cells"]["c1"]["v_cfg5"]["status"], "succeeded")
        self.assertTrue(Path(updated_exp["cells"]["c1"]["v_cfg5"]["resultImage"]["path"]).is_file())

    def test_agent_first_plan_apply_builders_preview_run_feedback_and_chained_derivation(self):
        # Create sample PNGs from two artists
        sample_dir = self.root / "agent_samples"
        s1 = _make_png(sample_dir / "a_01.png", prompt="1.2::art_a::, shiny skin, bokeh", artist="art_a", vibe_imgs=["v1"], vibe_strengths=[0.2])
        s2 = _make_png(sample_dir / "a_02.png", prompt="1.2::art_a::, solo", artist="art_a", vibe_imgs=["v1"], vibe_strengths=[0.4])
        _make_png(sample_dir / "b_01.png", prompt="1girl", artist="art_b")

        insp = self.client.post("/api/compare/v2/inspect-path", json={"path": str(s1)})
        self.assertEqual(insp.status_code, 200, insp.text)
        self.assertEqual(insp.json()["artist"], "art_a")
        self.assertIn("shiny skin", insp.json()["promptTags"])

        # Declarative plan/apply: imports matching artist via folder evenly, builds matrix + ablate + regex + seed_fanout
        plan_payload = {
            "artist": "art_a",
            "experiment": {"name": "Agent 矩阵与消融", "upsertByName": True},
            "brief": {
                "goal": "测试 CFG × Vibe 缩放与去高光词消融",
                "hypothesis": "Vibe x0.5 搭配 CFG 5 更干净",
                "tags": ["矩阵", "消融"],
                "updatedBy": "TestAgent",
            },
            "caseSources": [
                {
                    "source": "folder",
                    "path": str(sample_dir),
                    "artistFilter": "art_a",
                    "sample": "evenly",
                    "limit": 2,
                }
            ],
            "variants": [
                {
                    "type": "matrix",
                    "axes": [
                        {"axis": "scale", "values": [5.0]},
                        {"axis": "vibe_scale", "values": ["off", 0.5], "labels": ["Off", "x0.5"]},
                    ],
                },
                {
                    "type": "ablate",
                    "mode": "leave_one_out",
                    "tags": ["shiny skin"],
                },
                {
                    "type": "single",
                    "name": "降权+Seed+2",
                    "promptDiff": {
                        "regexReplaces": [{"pattern": r"1\.2::(.*?)::", "replacement": r"0.85::\1::"}],
                    },
                    "paramOverrides": {"seedOffset": 2, "smea": True, "skip_cfg_above_sigma": 20.0},
                },
            ],
        }
        applied = self.client.post("/api/compare/v2/plan/apply", json=plan_payload)
        self.assertEqual(applied.status_code, 200, applied.text)
        app_data = applied.json()
        exp_id = app_data["experiment"]["id"]
        self.assertEqual(app_data["experiment"]["caseCount"], 2)
        self.assertEqual(app_data["variantsAdded"]["addedCount"], 4)
        # No generation job submitted during plan/apply
        self.assertIsNone(app_data["experiment"]["activeJobId"])
        # Case 2 (a_02) lacks 'shiny skin' -> ablate cell is no-op and excluded from runnableCount (2*5 - 1 = 9)
        preview = app_data["preview"]
        self.assertGreaterEqual(preview["noopCount"], 1)
        self.assertEqual(preview["runnableCount"], 9)

        # Idempotent re-apply skips duplicate cases & variants
        reapplied = self.client.post("/api/compare/v2/plan/apply", json=plan_payload).json()
        self.assertEqual(reapplied["casesImported"][0]["importedCount"], 0)
        self.assertEqual(reapplied["variantsAdded"]["addedCount"], 0)

        # Compact cases & summary readback
        cases_page = self.client.get(f"/api/compare/v2/experiments/{exp_id}/cases?limit=1&compact=true").json()
        self.assertEqual(cases_page["total"], 2)
        self.assertEqual(len(cases_page["cases"]), 1)

        # Run only 1 variant subset via variantIds filter
        exp_full = self.client.get(f"/api/compare/v2/experiments/{exp_id}").json()
        ablate_var = next(v for v in exp_full["variants"] if "shiny skin" in v["name"])
        run_sub = self.client.post(
            f"/api/compare/v2/experiments/{exp_id}/run",
            json={"variantIds": [ablate_var["id"]], "frameInterval": 0.01},
        )
        self.assertEqual(run_sub.status_code, 200, run_sub.text)
        job_id = run_sub.json()["id"]
        for _ in range(40):
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.05)
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(job["result"]["total"], 1)

        # Rate & note the succeeded cell, then read back feedback & summary
        c1_id = exp_full["cases"][0]["id"]
        self.client.patch(
            f"/api/compare/v2/experiments/{exp_id}/cells/{c1_id}/{ablate_var['id']}",
            json={"rating": "star", "note": "去高光后画面通透很多"},
        )
        summary = self.client.get(f"/api/compare/v2/experiments/{exp_id}/summary").json()
        self.assertEqual(summary["ratingCounts"]["star"], 1)
        self.assertEqual(summary["brief"]["goal"], "测试 CFG × Vibe 缩放与去高光词消融")

        fb = self.client.get(f"/api/compare/v2/experiments/{exp_id}/feedback?ratings=star").json()
        self.assertEqual(fb["totalFeedbackItems"], 1)
        self.assertEqual(fb["items"][0]["note"], "去高光后画面通透很多")

        # Update brief conclusion
        brief_up = self.client.patch(
            f"/api/compare/v2/experiments/{exp_id}/brief",
            json={"conclusion": "去 shiny skin 为首选方向"},
        ).json()
        self.assertEqual(brief_up["conclusion"], "去 shiny skin 为首选方向")

        # Chained round 2 from ★ resultImage
        round2 = self.client.post(
            "/api/compare/v2/plan/apply",
            json={
                "artistId": app_data["artist"]["id"],
                "experiment": {"name": "第二轮链式精调"},
                "caseSources": [
                    {
                        "source": "experiment",
                        "sourceExperimentId": exp_id,
                        "ratings": ["star"],
                        "useResultImage": True,
                    }
                ],
                "variants": [
                    {"type": "seed_fanout", "offsets": [1, 2]},
                ],
            },
        )
        self.assertEqual(round2.status_code, 200, round2.text)
        r2_data = round2.json()
        self.assertEqual(r2_data["experiment"]["caseCount"], 1)
        r2_cases = self.client.get(f"/api/compare/v2/experiments/{r2_data['experiment']['id']}/cases").json()["cases"]
        self.assertEqual(r2_cases[0]["origin"]["rating"], "star")
        self.assertEqual(r2_cases[0]["origin"]["sourceType"], "result_image")

        # Verify pure regex helper directly too
        self.assertEqual(
            apply_tag_diff("1.2::art_a::, solo", {"regexReplaces": [{"pattern": r"1\.2::", "replacement": "0.9::"}]}),
            "0.9::art_a::, solo",
        )
        eff = resolve_cell_effective(
            exp_full["cases"][0],
            next(v for v in exp_full["variants"] if v["name"] == "降权+Seed+2"),
        )
        self.assertEqual(eff["effectiveParams"]["seed"], exp_full["cases"][0]["template"]["seed"] + 2)
        self.assertTrue(eff["effectiveParams"]["smea"])
        self.assertEqual(eff["effectiveParams"]["skip_cfg_above_sigma"], 20.0)

    def test_compare_studio_skill_mirror_parity_and_cli_discovery(self):
        agents_dir = Path(".agents/skills/compare-studio")
        claude_dir = Path(".claude/skills/compare-studio")
        for rel in ("SKILL.md", "scripts/client.py", "references/recipes.md"):
            a_file = agents_dir / rel
            c_file = claude_dir / rel
            self.assertTrue(a_file.is_file(), f"Missing {a_file}")
            self.assertTrue(c_file.is_file(), f"Missing {c_file}")
            self.assertEqual(a_file.read_text(encoding="utf-8"), c_file.read_text(encoding="utf-8"))

    def test_experiment_similarity_auto_computation_and_backfill(self):
        artist = self.client.post("/api/compare/v2/artists", json={"name": "sim_artist"}).json()
        exp = self.client.post(
            "/api/compare/v2/experiments",
            json={"artistId": artist["id"], "name": "Similarity Test"},
        ).json()
        src_img = _make_png(self.root / "sim_src.png", artist="sim_artist", prompt="1girl, shiny skin", scale=6.0)
        v_other = _make_png(self.root / "sim_var_pre.png", artist="sim_artist", prompt="1girl", scale=6.0)
        # Make v_other slightly darker so similarity is < 1.0
        Image.new("RGB", (64, 64), (120, 120, 120)).save(v_other, format="PNG")

        var_remove = {
            "id": "v_rm",
            "name": "去高光",
            "role": "variant",
            "order": 1,
            "visible": True,
            "promptDiff": {"added": [], "removed": ["shiny skin"]},
        }
        exp["cases"] = [
            {
                "id": "c_sim",
                "name": "sim_src",
                "artist": "sim_artist",
                "template": {
                    "prompt": "1girl, shiny skin",
                    "negative": "lowres",
                    "seed": 77,
                    "width": 64,
                    "height": 64,
                    "steps": 28,
                    "scale": 6.0,
                    "sampler": "k_euler",
                    "model": "nai-diffusion-4-5-full",
                    "sourceImage": {"filename": "sim_src.png", "sourcePath": str(src_img)},
                },
            }
        ]
        exp["variants"].append(var_remove)
        # Pre-existing succeeded variant without similarity -> should backfill + get vsBaseline when baseline completes
        exp["cells"] = {
            "c_sim": {
                "v_rm": {"status": "succeeded", "resultImage": {"path": str(v_other), "seed": 77}},
            }
        }
        self.client.put(f"/api/compare/v2/experiments/{exp['id']}", json=exp)

        # Backfill endpoint computes vsSource on v_rm
        backfill = self.client.post(f"/api/compare/v2/experiments/{exp['id']}/compute-similarity", json={})
        self.assertEqual(backfill.status_code, 200, backfill.text)
        bf_data = backfill.json()
        self.assertEqual(bf_data["updatedCells"], 1)
        self.assertIsNotNone(bf_data["byVariant"][1]["avgSimVsSource"])

        # Now run only the baseline cell; when it finishes, it computes its own vsSource AND refreshes v_rm's vsBaseline!
        base_id = exp["variants"][0]["id"]
        run_resp = self.client.post(
            f"/api/compare/v2/experiments/{exp['id']}/run",
            json={"variantIds": [base_id]},
        )
        self.assertEqual(run_resp.status_code, 200, run_resp.text)
        job_id = run_resp.json()["id"]
        for _ in range(40):
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.05)
        self.assertEqual(job["status"], "succeeded")

        after = self.client.get(f"/api/compare/v2/experiments/{exp['id']}").json()
        self.assertIn("vsSource", after["cells"]["c_sim"][base_id]["similarity"])
        self.assertIn("vsBaseline", after["cells"]["c_sim"]["v_rm"]["similarity"])

        summary = self.client.get(f"/api/compare/v2/experiments/{exp['id']}/summary").json()
        self.assertIsNotNone(summary["variants"][0]["avgSimVsSource"])
        self.assertIsNotNone(summary["variants"][1]["avgSimVsBaseline"])
        agg = self.client.get(f"/api/compare/v2/artists/{artist['id']}/diff-groups").json()
        rm_grp = next(g for g in agg["groups"] if not g["isBaseline"])
        self.assertIsNotNone(rm_grp["avgSimVsBaseline"])

    def test_get_experiment_triggers_background_similarity_backfill(self) -> None:
        from PIL import Image

        src = self.root / "bg_src.png"
        out_img = self.root / "bg_out.png"
        Image.new("RGB", (64, 64), (110, 120, 130)).save(src)
        Image.new("RGB", (64, 64), (115, 125, 135)).save(out_img)

        artist = self.client.post("/api/compare/v2/artists", json={"name": "bg_sim_artist"}).json()
        exp = self.client.post(
            "/api/compare/v2/experiments",
            json={
                "artistId": artist["id"],
                "name": "Background Similarity",
                "cases": [
                    {
                        "id": "c_bg",
                        "label": "bg case",
                        "template": {
                            "prompt": "1girl, bg",
                            "negativePrompt": "lowres",
                            "params": {"seed": 10},
                            "sourceImage": {"sourcePath": str(src)},
                        },
                    }
                ],
            },
        ).json()
        base_id = exp["variants"][0]["id"]
        exp["cells"] = {
            "c_bg": {
                base_id: {"status": "succeeded", "resultImage": {"path": str(out_img), "seed": 10}},
            }
        }
        self.client.put(f"/api/compare/v2/experiments/{exp['id']}", json=exp)

        # First GET triggers background backfill; subsequent GET observes populated similarity
        self.client.get(f"/api/compare/v2/experiments/{exp['id']}")
        sim_data = None
        for _ in range(40):
            cur = self.client.get(f"/api/compare/v2/experiments/{exp['id']}").json()
            cell = cur["cells"]["c_bg"][base_id]
            if isinstance(cell.get("similarity"), dict) and "vsSource" in cell["similarity"]:
                sim_data = cell["similarity"]["vsSource"]
                break
            time.sleep(0.05)
        self.assertIsNotNone(sim_data)
        self.assertIn("similarity", sim_data)
        self.assertIn("dhashDistance", sim_data)

    def test_hash_deduplication_within_same_experiment_and_across_experiments(self) -> None:
        import base64
        import shutil

        orig = _make_png(self.root / "hash_dedup" / "orig.png", artist="hash_artist", seed=9001)
        copy_same_dir = self.root / "hash_dedup" / "copy_renamed.png"
        shutil.copy2(orig, copy_same_dir)
        copy_other_folder = self.root / "hash_dedup_folder_2" / "another_name.png"
        copy_other_folder.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(orig, copy_other_folder)
        distinct_img = _make_png(self.root / "hash_dedup" / "distinct.png", artist="hash_artist", seed=9002)

        # Inspect returns identical source_hash regardless of upload filename
        b64_data = "data:image/png;base64," + base64.b64encode(orig.read_bytes()).decode("ascii")
        insp1 = self.client.post("/api/image-meta/inspect", json={"image_base64": b64_data, "filename": "a.png"}).json()
        insp2 = self.client.post("/api/image-meta/inspect", json={"image_base64": b64_data, "filename": "b.png"}).json()
        self.assertTrue(insp1.get("source_hash"))
        self.assertEqual(insp1["source_hash"], insp2["source_hash"])

        artist = self.client.post("/api/compare/v2/artists", json={"name": "hash_artist"}).json()
        exp1 = self.client.post(
            "/api/compare/v2/experiments",
            json={"artistId": artist["id"], "name": "Exp One"},
        ).json()
        exp2 = self.client.post(
            "/api/compare/v2/experiments",
            json={"artistId": artist["id"], "name": "Exp Two"},
        ).json()

        # Importing orig + a renamed duplicate in one batch adds 1 and skips 1
        imp1 = self.client.post(
            f"/api/compare/v2/experiments/{exp1['id']}/cases/import",
            json={"source": "paths", "paths": [str(orig), str(copy_same_dir)]},
        )
        self.assertEqual(imp1.status_code, 200, imp1.text)
        self.assertEqual(imp1.json()["importedCount"], 1)
        self.assertEqual(imp1.json()["skippedDuplicates"], 1)

        # Appending external folder containing renamed copy skips it; folder with distinct image appends 1
        append_dup = self.client.post(
            "/api/compare/v2/import-folder/commit",
            json={
                "path": str(copy_other_folder.parent),
                "artistMode": "single_artist",
                "targetExperimentId": exp1["id"],
            },
        )
        self.assertEqual(append_dup.status_code, 200, append_dup.text)
        self.assertEqual(append_dup.json()["appended_cases"], 0)
        self.assertEqual(append_dup.json()["skipped_duplicates"], 1)

        # Importing the distinct image into exp1 succeeds, and importing orig into exp2 also succeeds
        imp_distinct = self.client.post(
            f"/api/compare/v2/experiments/{exp1['id']}/cases/import",
            json={"source": "paths", "paths": [str(distinct_img)]},
        )
        self.assertEqual(imp_distinct.json()["importedCount"], 1)

        imp_exp2 = self.client.post(
            f"/api/compare/v2/experiments/{exp2['id']}/cases/import",
            json={"source": "paths", "paths": [str(orig)]},
        )
        self.assertEqual(imp_exp2.json()["importedCount"], 1)
        self.assertEqual(imp_exp2.json()["skippedDuplicates"], 0)

    def test_high_resolution_thumbnail_tiers(self) -> None:
        from tags_machine_core.web.services.result_index import THUMBNAIL_SIZES

        self.assertIn(960, THUMBNAIL_SIZES)
        self.assertIn(1280, THUMBNAIL_SIZES)
        hi_res = self.root / "hi_res_src.png"
        Image.new("RGB", (1400, 1800), (40, 80, 120)).save(hi_res)
        self.client.app.state.result_index.add_root(hi_res.parent)
        resp = self.client.get("/api/results/thumb", params={"path": str(hi_res), "size": 1280})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("content-type"), "image/webp")

    def test_import_cases_paths_supports_folders_quotes_artist_filter_and_skip_invalid(self) -> None:
        folder = self.root / "pasted_dir"
        match_1 = _make_png(folder / "m1.png", artist="path_artist", seed=501)
        match_2 = _make_png(folder / "sub" / "m2.png", artist="path_artist", seed=502)
        other_1 = _make_png(folder / "o1.png", artist="wrong_artist", seed=503)
        single_file = _make_png(self.root / "single_match.png", artist="path_artist", seed=504)

        artist = self.client.post("/api/compare/v2/artists", json={"name": "path_artist"}).json()
        exp = self.client.post(
            "/api/compare/v2/experiments",
            json={"artistId": artist["id"], "name": "Path Import"},
        ).json()

        resp = self.client.post(
            f"/api/compare/v2/experiments/{exp['id']}/cases/import",
            json={
                "source": "paths",
                "paths": [f'"{folder}"', f"'{single_file}'", str(self.root / "missing_path.png")],
                "recursive": True,
                "skipInvalid": True,
                "artistFilter": "path_artist",
                "strictArtistMatch": True,
            },
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["importedCount"], 3)
        self.assertEqual(data["skippedDuplicates"], 0)
        self.assertEqual(data["skippedArtistMismatch"], 1)
        self.assertEqual(len(data["errors"]), 1)
        self.assertIn("missing_path.png", data["errors"][0]["path"])

        # Re-importing the same paths deduplicates all 3 matching files
        again = self.client.post(
            f"/api/compare/v2/experiments/{exp['id']}/cases/import",
            json={
                "source": "paths",
                "paths": [str(match_1), str(match_2), str(other_1), str(single_file)],
                "skipInvalid": True,
            },
        ).json()
        self.assertEqual(again["importedCount"], 1)  # other_1 now added when artistFilter not set
        self.assertEqual(again["skippedDuplicates"], 3)

    def test_import_cases_paths_space_separated_and_dry_run_preview(self) -> None:
        folder = self.root / "space_preview_dir"
        p1 = _make_png(folder / "p1.png", artist="preview_artist", seed=601)
        p2 = _make_png(folder / "p2.png", artist="preview_artist", seed=602)
        p3 = _make_png(folder / "p3.png", artist="other_artist", seed=603)

        artist = self.client.post("/api/compare/v2/artists", json={"name": "preview_artist"}).json()
        exp = self.client.post(
            "/api/compare/v2/experiments",
            json={"artistId": artist["id"], "name": "Space & Preview"},
        ).json()

        # Pre-seed p1 so preview flags it as duplicate
        self.client.post(
            f"/api/compare/v2/experiments/{exp['id']}/cases/import",
            json={"source": "paths", "paths": [str(p1)]},
        )

        # Pass space-separated paths in one string with dryRun=True
        space_joined = f"{p1} {p2} {p3}"
        preview = self.client.post(
            f"/api/compare/v2/experiments/{exp['id']}/cases/import",
            json={"source": "paths", "paths": [space_joined], "dryRun": True, "skipInvalid": True},
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        pdata = preview.json()
        self.assertTrue(pdata["dryRun"])
        self.assertEqual(pdata["totalScanned"], 3)
        self.assertEqual(pdata["importedCount"], 2)
        self.assertEqual(pdata["skippedDuplicates"], 1)
        self.assertEqual(len(pdata["previewItems"]), 3)
        statuses = {item["filename"]: item["status"] for item in pdata["previewItems"]}
        self.assertEqual(statuses["p1.png"], "duplicate")
        self.assertEqual(statuses["p2.png"], "ready")
        self.assertEqual(statuses["p3.png"], "ready")

        # Verify dryRun did not persist any new cases
        exp_after = self.client.get(f"/api/compare/v2/experiments/{exp['id']}").json()
        self.assertEqual(len(exp_after["cases"]), 1)

        # Now actually commit using the same space-joined string
        committed = self.client.post(
            f"/api/compare/v2/experiments/{exp['id']}/cases/import",
            json={"source": "paths", "paths": [space_joined], "skipInvalid": True},
        ).json()
        self.assertFalse(committed["dryRun"])
        self.assertEqual(committed["importedCount"], 2)
        self.assertEqual(committed["skippedDuplicates"], 1)
