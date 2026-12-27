import base64
import json
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from PIL.PngImagePlugin import PngInfo
import pytest

from tags_machine_core.web.services.compare_v2 import CompareV2Store
from tags_machine_core.web.services.history_compare_catalog import case_id
from tags_machine_core.web.services.history_compare_import import HistoryCompareImport


def make_pair(output, run, seed=42):
    folder = output / run / "group_001"
    folder.mkdir(parents=True, exist_ok=True)
    for name, word, reference in (("a", "red", b"first"), ("b", "blue", b"second")):
        text = PngInfo()
        text.add_text("artist", "test style")
        text.add_text("Source", "nai-diffusion-4-5-full")
        text.add_text("Comment", json.dumps({
            "prompt": word + ", sky", "uc": "fog", "width": 64, "height": 64,
            "seed": seed, "steps": 28, "scale": 5, "sampler": "k_euler",
            "reference_image_multiple": [base64.b64encode(reference).decode()],
            "reference_strength_multiple": [0.4],
            "reference_information_extracted_multiple": [1],
        }))
        Image.new("RGB", (64, 64)).save(folder / (name + ".png"), pnginfo=text)


def test_preview_commit_reimport_and_new_batch(tmp_path):
    output = tmp_path / "history"
    store = CompareV2Store(tmp_path / "studio")
    service = HistoryCompareImport(store, output)
    make_pair(output, "compare_first")
    service.catalog.scan()
    key, = service.catalog.groups
    with patch.object(service.catalog, "refresh"):
        assert service.listing()["pendingRuns"] == 1
        preview = service.preview(key)
        assert preview["failed"] == 0 and preview["token"]
        assert not store.get_index()["experiments"]
        assert not (store.root / "history_vibes").exists()
        result = service.commit(preview["token"])
        eid = result["experimentId"]
        assert service.commit(preview["token"])["added"] == 0
        assert service.listing()["pendingRuns"] == 0
        assert service.preview(key)["experimentId"] == eid
        assert service.preview(key)["token"] is None
        exp = store._load_experiment_unlocked(eid)
        variant = exp["variants"][1]
        material, = variant["vibeOverride"]["paths"]
        target = Path(preview["rows"][0]["result"]).stem
        assert Path(material).read_bytes() == {"a": b"first", "b": b"second"}[target]
        assert store.preview_experiment_run(eid, skip_completed=False)["runnableCount"] == 2
        case = exp["cases"][0]["id"]
        store.patch_cell(eid, case, variant["id"], {"rating": "star"})

        make_pair(output, "compares/compare_second", seed=43)
        service.catalog.scan()
        assert service.listing()["pendingRuns"] == 1
        appended = service.preview(key)
        assert appended["newRows"] == 1 and appended["experimentId"] == eid
        store.patch_cell(eid, case, variant["id"], {"note": "keep"})
        with pytest.raises(ValueError, match="重新预览"):
            service.commit(appended["token"])
        assert service.commit(service.preview(key)["token"])["added"] == 1
        exp = store._load_experiment_unlocked(eid)
        assert len(exp["cases"]) == 2
        assert exp["cells"][case][variant["id"]]["rating"] == "star"
        assert exp["cells"][case][variant["id"]]["note"] == "keep"
        assert service.listing()["pendingRuns"] == 0


def test_retired_pairs_stay_out_of_import_without_hiding_new_samples(tmp_path):
    output = tmp_path / "history"
    store = CompareV2Store(tmp_path / "studio")
    service = HistoryCompareImport(store, output)
    make_pair(output, "compare_old")
    service.catalog.scan()
    key, = service.catalog.groups
    pair, = service.catalog.group(key)["pairs"]
    stale = service.preview(key)["token"]
    index = store.get_index()
    index["retiredHistoryCases"] = {key: {
        case_id(pair): {"run": pair["run"], "stamps": sorted(pair["stamps"])},
    }}
    store._save_index_unlocked(index)
    with patch.object(service.catalog, "refresh"):
        assert not service.listing()["groups"]
        assert service.listing()["pendingRuns"] == 0
        with pytest.raises(ValueError, match="已废弃"):
            service.preview(key)
        with pytest.raises(ValueError, match="重新预览"):
            service.commit(stale)

        make_pair(output, "compare_new", seed=43)
        service.catalog.scan()
        assert service.listing()["pendingRuns"] == 1
        plan = service.preview(key)
        assert [row["run"] for row in plan["rows"]] == ["compare_new"]
        assert service.commit(plan["token"])["added"] == 1
        assert service.listing()["pendingRuns"] == 0

        make_pair(output, "compare_old", seed=1042)
        service.catalog.scan()
        assert service.listing()["pendingRuns"] == 1
        assert service.preview(key)["newRows"] == 1


def test_one_bad_row_blocks_entire_group_and_stale_confirmation(tmp_path):
    output = tmp_path / "history"
    make_pair(output, "compare_first")
    make_pair(output, "compares/compare_second")
    service = HistoryCompareImport(CompareV2Store(tmp_path / "studio"), output)
    service.catalog.scan()
    key, = service.catalog.groups
    preview = service.preview(key)
    assert preview["token"] and len(preview["rows"]) == 2
    Path(preview["rows"][1]["base"]).unlink()
    with pytest.raises((OSError, ValueError)):
        service.commit(preview["token"])
    blocked = service.preview(key)
    assert blocked["failed"] == 1 and len(blocked["rows"]) == 2
    assert not blocked["token"]
    assert not service.store.get_index()["experiments"]
