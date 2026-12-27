"""Web 和 tm-core 直接读取同一份派生清单。所有出图都来自测试桩。"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from tags_machine_core.cli import main
from tags_machine_core.compose_contracts import links, review
from tags_machine_core.compose_contracts.parser import split_front_matter
from tests.test_contract_generation import setup, submit  # noqa: F401


def command(setup, *args):
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(["contract", *args, "--config", str(setup.output.parent / "config.yaml")])
    assert code == 0, out.getvalue()
    return json.loads(out.getvalue())


def test_opening_preview_reads_only_the_requested_markdown(setup, monkeypatch):
    svc = setup.service
    cid = setup.detail["id"]
    before = svc.store.read(cid)
    monkeypatch.setattr(svc, "_load_sources", lambda *_: pytest.fail("preview loaded sources"))
    monkeypatch.setattr(svc, "_contract_images", lambda *_: pytest.fail("preview scanned results"))
    response = setup.client.get(f"/api/contracts/{cid}/preview", params={"frame": "f02"})
    assert response.status_code == 200
    preview = response.json()
    assert preview["frame_count"] == 2
    assert preview["frames"] == [{"id": "f02", "title": "Sitting",
                                  "positive": setup.detail["frames"][1]["prompts"]["positive"]}]
    assert svc.preview(cid, "missing")["frames"][0]["id"] == "f01"
    assert svc.store.read(cid).hash == before.hash


def test_action_cache_rechecks_text_classification_and_member_order(setup, monkeypatch):
    svc = setup.service
    group = "stn_20260101_0001"
    root = svc.sources.action_root / group
    for i in range(3, 7):
        (root / f"{i}_item").mkdir()
        (root / f"{i}_item" / "tags.txt").write_text(f"item {i}", encoding="utf-8")
    reader = svc.sources.reader
    calls = []
    read = reader.read

    def count(path):
        calls.append(Path(path).name)
        return read(path)

    monkeypatch.setattr(reader, "read", count)
    first = svc.action_group(group)
    assert svc.action_group(group) == first
    assert sorted(calls) == ["3_item", "4_item", "5_item", "6_item"]
    (root / "01_站立" / "classify.yaml").write_text("phase: second\n", encoding="utf-8")
    (root / "4_item" / "tags.txt").write_text("a changed action", encoding="utf-8")
    (root / "3_item" / "tags.txt").unlink()
    second = svc.action_group(group)
    assert sorted(calls[4:]) == ["01_站立", "4_item"]
    assert second["members"][0]["classify"]["phase"] == "second"
    assert second["members"][2]["positive"] == "a changed action"
    assert [row["index"] for row in second["members"]] == [1, 2, 3, 4, 5]


def test_reused_thumbnail_uses_existing_image_index_after_restart(setup, monkeypatch):
    from tags_machine_core.compose_contracts import service as service_module

    submit(setup)
    child = setup.service.clone(setup.detail["id"], with_frames=True)["id"]
    assert submit(setup, child)["cache_hit"]
    before = setup.service.results(child)
    restarted = service_module.ContractService(root=setup.service.store.root,
                                              design_root=setup.service.design_root, output_dir=setup.output)
    monkeypatch.setattr(service_module, "read_png_text_chunks", lambda *_: pytest.fail("reopened indexed PNG"))
    assert restarted.results(child) == before


def test_cli_and_web_clone_snapshot_picks_versions_and_prompts(setup):
    svc = setup.service
    parent = setup.detail["id"]
    path = submit(setup)["images"][0]["path"]
    original = svc.store.read(parent)
    svc.update_picks(parent, "f01", add=[Path(path).as_posix(), path])
    assert len(svc.picks(parent)["f01"]) == 1
    url = f"/api/contracts/{parent}/clone"
    assert setup.client.post(url, json={"hash": "changed"}).status_code == 409
    assert not (setup.output / links.LINKS_DIR).exists()
    plain = command(setup, "clone", parent)
    assert not plain["frame_count"] and "linked" not in svc.results(plain["id"])
    response = setup.client.post(url, json={"title": "试验版本", "requirements": "换背景", "hash": original.hash})
    assert response.status_code == 200, response.text
    child = response.json()
    assert child["request"]["title"] == "试验版本" and child["request"]["requirements"] == "换背景"
    assert child["request"]["status"] == "pending" and child["request"]["derived_from"] == child["derived_from"]
    assert child["frames"] == setup.detail["frames"]
    assert child["linked_summary"]["images"] == 1
    cli = command(setup, "clone", parent, "--with-frames", "--expected-hash", original.hash)
    assert cli["linked_summary"] == child["linked_summary"]
    assert cli["derived_from"]["contract_id"] == parent
    assert svc.store.read(parent).hash == original.hash
    assert len(setup.generated) == 1
    svc.update_picks(parent, "f01", remove=[path])
    submit(setup, seed=23)
    assert len(svc.results(parent)["frames"]["f01"]) == 2
    for child_id in (child["id"], cli["id"]):
        api = f"/api/contracts/{child_id}"
        results = setup.client.get(api + "/results").json()
        assert results["frames"] == results["picks"] == {}
        image, = results["linked"]["frames"]["f01"]
        assert image["path"] == path and image["source_picked"] and not image["picked"] and image["current"]
        params = {"record_id": image["record_id"]}
        assert setup.client.get(api + "/frames/f02/image-prompts", params=params).status_code == 404
        assert setup.client.get(api + "/frames/f01/image-prompts", params={"record_id": "wrong"}).status_code == 404
        report = command(setup, "results", child_id, "--frames", "f01")
        assert report["images"] == 0 and report["frames"][0]["status"] == "missing"
        assert report["frames"][0]["linked"]["latest_round"][0]["source_contract_id"] == parent
        svc.update_picks(child_id, "f01", add=[path])
        current = svc.store.read(child_id)
        edited = svc.save_frame(child_id, "f01", {"positive": "rain"}, expected_hash=current.hash)
        old, = svc.results(child_id)["linked"]["frames"]["f01"]
        assert old["picked"] and not old["current"] and path not in svc.picks(parent).get("f01", [])
        assert not review.results_report(svc, child_id, current_only=True)["linked"]["images"]
        assert not review.results_report(svc, child_id, artist="other")["linked"]["images"]
        frame = api + "/frames/f01"
        prompts = setup.client.get(frame + "/image-prompts", params=params).json()["prompts"]
        assert prompts == setup.detail["frames"][0]["prompts"]
        assert setup.client.put(frame, json={"prompts": prompts, "hash": current.hash}).status_code == 409
        assert setup.client.put(frame, json={"prompts": prompts, "hash": edited["file"]["hash"]}).status_code == 200
        assert svc.results(child_id)["linked"]["frames"]["f01"][0]["current"]
    assert svc.store.read(parent).hash == original.hash


def test_multigeneration_reuse_has_one_path_and_two_records_then_new_shot(setup):
    svc = setup.service
    parent = setup.detail["id"]
    submit(setup)
    child = svc.clone(parent, with_frames=True)["id"]
    assert submit(setup, child)["cache_hit"]
    rows = svc.results(child)
    assert rows["linked"]["counts"] == {"images": 0, "records": 1, "frames": 1}
    grand = svc.clone(child, with_frames=True)
    assert grand["linked_summary"]["images"] == 1 and grand["linked_summary"]["records"] == 2
    report = command(setup, "results", grand["id"], "--all", "--frames", "f01")
    images = report["frames"][0]["linked"]["all_images"]
    assert {im["source_contract_id"] for im in images} == {parent, child}
    assert len({im["record_id"] for im in images}) == 2
    assert len({im["path"] for im in images}) == 1
    raw = "## f01 New shot\nsource: custom\ncharacters: c1\n\n```positive\nstanding, smiling\n```\n"
    path = setup.output.parent / "new.md"
    path.write_text(raw, encoding="utf-8")
    command(setup, "replace-frame", child, "f01", "--file", str(path), "--new-shot")
    reset = svc.results(child)
    assert reset["linked"]["frames"] == reset["frames"] == {}
    assert svc.results(grand["id"])["linked"]["counts"]["records"] == 2
    submit(setup, child, seed=30)
    sibling = svc.clone(child, with_frames=True)
    assert sibling["linked_summary"]["records"] == 1
    assert svc.results(sibling["id"])["linked"]["frames"]["f01"][0]["source_contract_id"] == child


def test_backfill_only_confirmed_frames_and_no_relink_after_reimport(setup):
    svc = setup.service
    parent = setup.detail["id"]
    submit(setup)
    submit(setup, frames="f02")
    _, lines, start = split_front_matter(svc.store.read(parent).text)
    body = "\n".join(lines[start:])
    child = svc.clone(parent)["id"]
    svc.import_frames(child, body)
    existing = submit(setup, child, seed=31)["images"][0]["path"]
    svc.update_picks(child, "f01", add=[existing])
    before = svc.store.read(child)
    url = f"/api/contracts/{child}/history-link"
    payload = {"source": parent, "frames": ["f01"], "hash": before.hash, "source_hash": setup.detail["file"]["hash"]}
    for change, expected in [({"frames": ["f03"]}, 400), ({"frames": ["f01", "f01"]}, 400),
                             ({"hash": "bad"}, 409), ({"source_hash": "bad"}, 409), ({"source": child}, 400)]:
        assert setup.client.put(url, json={**payload, **change}).status_code == expected
    preview = setup.client.put(url, json={**payload, "dry_run": True}).json()
    assert preview["linked_summary"]["images"] == 1 and svc.store.read(child).hash == before.hash
    assert not (setup.output / links.LINKS_DIR).exists()
    linked = command(setup, "link-history", child, "--source", parent, "--frames", "f01",
                     "--expected-hash", before.hash, "--source-hash", payload["source_hash"])
    assert linked["linked_summary"] == preview["linked_summary"]
    assert svc.store.read(child).text.replace(next(line for line in svc.store.read(child).text.splitlines(True)
                                                   if line.startswith("derived_from:")), "") == before.text
    assert setup.client.put(url, json={**payload, "hash": linked["file_hash"]}).status_code == 400
    assert set(svc.results(child)["linked"]["frames"]) == {"f01"}
    assert svc.results(child)["frames"]["f01"][0]["picked"]
    svc.import_frames(child, body.replace("Standing", "Standing outside"))
    assert set(svc.results(child)["linked"]["frames"]) == {"f01"}
    svc.import_frames(child, body.replace("f01", "f09"))
    assert not svc.results(child)["linked"]["frames"]
    svc.import_frames(child, body)
    assert not svc.results(child)["linked"]["frames"] and not svc.results(child)["frames"]
    assert not svc.clone(child, with_frames=True)["linked_summary"]["images"]


def test_missing_records_are_not_replaced_and_failed_attempts_are_independent(setup, monkeypatch):
    svc = setup.service
    parent = setup.detail["id"]
    path = Path(submit(setup)["images"][0]["path"])
    events = [dict(status=status, frame_id="f01", artist="style", error="reason", at=100, run="r", job="j")
              for status in ("failed", "cancelled", "running", "queued")]
    monkeypatch.setattr(review, "generation_attempts", lambda _, cid: events if cid == parent else [])
    child = svc.clone(parent, with_frames=True)
    assert child["linked_summary"]["attempts"] == 2
    report = review.results_report(svc, child["id"])
    assert report["frames"][0]["status"] == "missing"
    assert [a["status"] for a in report["frames"][0]["linked"]["attempts"]] == ["failed", "cancelled"]
    svc.store.path_for(parent).unlink()
    assert svc.results(child["id"])["linked"]["source_available"] is False
    assert svc.results(child["id"])["linked"]["counts"]["images"] == 1
    path.write_bytes(path.read_bytes() + b"changed")
    assert svc.results(child["id"])["linked"]["missing"] == 1
    manifest = setup.output / links.LINKS_DIR / (child["derived_from"]["history_id"] + ".json")
    text = manifest.read_text(encoding="utf-8")
    assert str(path.name) not in text and "standing" not in text
    manifest.write_text(text.replace(child["id"], "unrelated"), encoding="utf-8")
    assert svc.results(child["id"])["linked"]["error"]
    manifest.unlink()
    assert svc.results(child["id"])["linked"]["error"]


def test_failed_child_write_removes_unpublished_manifest(setup, monkeypatch):
    svc = setup.service
    def fail(*args, **kwargs):
        raise FileExistsError
    monkeypatch.setattr(svc.store, "write", fail)
    with pytest.raises(FileExistsError):
        svc.clone(setup.detail["id"], with_frames=True)
    assert not list((setup.output / links.LINKS_DIR).iterdir())


def test_web_reset_and_locked_child_preserve_parent_and_default_review(setup):
    svc = setup.service
    parent = setup.detail["id"]
    submit(setup)
    svc.set_frames_locked(parent, frames="f01", locked=True)
    child = svc.clone(parent, with_frames=True)
    cid = child["id"]
    assert child["frames"][0]["locked"]
    item = review.review_contract(svc, cid, frames="f01")["frames"][0]
    assert item["representative"] is None and "linked" not in item
    url = f"/api/contracts/{cid}/frames/f01"
    payload = {"prompts": {"positive": "rain"}, "hash": child["file"]["hash"], "new_shot": True}
    assert setup.client.put(url, json=payload).status_code == 400
    assert svc.results(cid)["linked"]["counts"]["images"] == 1
    svc.set_frames_locked(cid, frames="f01", locked=False)
    payload["hash"] = svc.store.read(cid).hash
    assert setup.client.put(url, json=payload).status_code == 200
    assert svc.results(cid)["linked"]["frames"] == {}
    assert svc.results(parent)["frames"]["f01"][0]["current"]


def test_linked_legacy_prompts_use_source_job_then_match_restored_child(setup, monkeypatch):
    from tags_machine_core.compose_contracts.generation import build_generation_batch
    from tags_machine_core.web.routes import contracts as routes

    def legacy(*args):
        batch = build_generation_batch(*args)
        for item in batch["items"]:
            del item["compose_request"]["compose"]["contract"]["prompts"]
        return batch

    monkeypatch.setattr(routes, "build_generation_batch", legacy)
    svc = setup.service
    parent = setup.detail["id"]
    submit(setup, negative="fog")
    child = svc.clone(parent, with_frames=True)
    cid = child["id"]
    monkeypatch.setattr(svc.store.history, "revisions", lambda *_: ())
    edited = svc.save_frame(cid, "f01", {"positive": "rain"}, expected_hash=child["file"]["hash"])
    image = svc.results(cid)["linked"]["frames"]["f01"][0]
    url = f"/api/contracts/{cid}/frames/f01"
    result = setup.client.get(url + "/image-prompts", params={"record_id": image["record_id"]}).json()
    assert result["source"] == "submitted" and result["prompts"]["negative"] == "fog"
    assert setup.client.put(url, json={"hash": edited["file"]["hash"], "prompts": result["prompts"]}).status_code == 200
    assert svc.results(cid)["linked"]["frames"]["f01"][0]["current"]
