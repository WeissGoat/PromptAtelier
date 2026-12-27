"""分阶段编写只共享契约正文。任务、轮次和复核包按范围隔离。"""

import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tags_machine_core.compose_contracts import ContractConflictError, ContractService
from tags_machine_core.compose_contracts.generation_client import GenerationClient
from tags_machine_core.compose_contracts.review import (
    pack_review_materials,
    unlock_review_materials,
)
from tags_machine_core.compose_contracts.selection import frame_base, select_frames
from tests import test_contract_review as review_tests


def frame(fid, word="initial"):
    return f"## {fid} {word}\nsource: custom\ncharacters: c1\n\n~~~positive\nchar_a, {word}\n~~~\n\n"


@pytest.fixture
def example():
    case = review_tests.ContractToolingTest()
    case.setUp()
    try:
        body = "### 已确认的计划\n保留此处\n\n" + "".join(frame(fid) for fid in ("f20", "f21", "f22"))
        case.cid = case._create(body=body)["id"]
        yield case
    finally:
        case.tearDown()


@pytest.mark.parametrize(("fid", "base"), [
    ("f46", "f46"), ("f46c1b", "f46"), ("f25B01", "f25"),
    ("f48_1", "f48"), ("f461", "f461"), ("f01a", "f01"),
])
def test_frame_base_keeps_the_entire_numeric_prefix(fid, base):
    assert frame_base(fid) == base


def test_section_accepts_extension_only_endpoints_and_keeps_contract_order():
    ids = ["f45", "f46c1", "f46c1b", "f47", "f48_2", "f48_1", "f49", "f461", "bg01"]
    frames = [{"id": fid} for fid in ids]
    assert select_frames(frames, None, section="f46-f48") == frames[1:6]
    assert select_frames(frames, None, section="f48") == frames[4:6]
    assert select_frames(frames, "f46c1b,f48_1", section="f46-f48") == [frames[2], frames[5]]
    assert select_frames(frames, "f46c1b-f48_2", section="f46-f48") == frames[2:5]
    for bad in ("f48-f46", "f46c1b", "f48_1", "f46-f50"):
        with pytest.raises(ValueError):
            select_frames(frames, None, section=bad)
    for outside in ("f49", "f461", "bg01"):
        with pytest.raises(ValueError, match="不属于阶段"):
            select_frames(frames, outside, section="f46-f48")
    with pytest.raises(ValueError, match="没有阶段端点"):
        select_frames([{"id": "f461"}, {"id": "f46_"}], None, section="f46")
    with pytest.raises(ValueError, match="没有帧"):
        select_frames(frames, "f48")


def test_extended_ids_in_insert_lock_and_review_pack(example):
    svc = example.service
    cid = example._create(body="".join(frame(fid) for fid in ("f45", "f46", "f46c1", "f48_1", "f49")))["id"]
    svc.edit_frames(cid, "f46c1", frame("f46c1b"), insert=True)
    svc.edit_frames(cid, "f48_1", frame("f48_2"), insert=True)
    with pytest.raises(ValueError, match="只能插入"):
        svc.edit_frames(cid, "f46c1", frame("f461"), insert=True)
    expected = ["f46", "f46c1", "f46c1b", "f48_1", "f48_2"]
    assert svc.set_frames_locked(cid, section="f46-f48", locked=True)["frames"] == expected
    assert svc.set_frames_locked(cid, section="f48", locked=False)["frames"] == expected[-2:]
    assert [f["id"] for f in svc.detail(cid)["frames"] if f["locked"]] == expected[:3]
    code, pack = example._cli("contract", "pack-review", cid, "--section", "f46-f48",
                              "--frames", "f46c1b,f48_1")
    assert code == 0
    assert pack["target_frames"] == ["f46c1b", "f48_1"]
    assert pack["context_frames"] == ["f46c1", "f48_2"]
    assert Path(pack["report_dir"]).parent.name == "f46-f48"


def _edit_section(root, design, cid, fid, barrier):
    service = ContractService(root=root, design_root=design)
    barrier.wait(timeout=30)
    service.set_frame(cid, fid, {"positive": f"char_a, edited_{fid}"})
    barrier.wait(timeout=30)
    service.edit_frames(cid, fid, frame(fid + "a"), insert=True)


def test_two_processes_preserve_both_edits_and_insertions(example):
    store = example.service.store
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    processes = [
        ctx.Process(target=_edit_section, args=(store.root, example.design, example.cid, fid, barrier))
        for fid in ("f21", "f22")
    ]
    for p in processes:
        p.start()
    try:
        for p in processes:
            p.join(timeout=45)
            assert p.exitcode == 0
    finally:
        for p in processes:
            if p.is_alive():
                p.terminate()
                p.join()
    frames = example.service.show(example.cid)["frames"]
    assert [f["id"] for f in frames] == ["f20", "f21", "f21a", "f22", "f22a"]
    for f in (frames[1], frames[3]):
        assert f["prompts"]["positive"] == f"char_a, edited_{f['id']}"


def test_busy_replace_rechecks_external_changes(example, monkeypatch):
    real_replace = os.replace
    store, cid = example.service.store, example.cid
    attempts = []

    def busy_once(source, target):
        attempts.append(target)
        if len(attempts) == 1:
            error = PermissionError("temporary Windows sharing violation")
            error.winerror = 5
            raise error
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", busy_once)
    saved = store.update(cid, lambda text: text + "first\n")
    assert len(attempts) == 2 and saved.text.endswith("first\n")

    def external_edit(source, target):
        Path(target).write_text(saved.text + "external\n", encoding="utf-8")
        busy_once(source, target)

    attempts.clear()
    monkeypatch.setattr(os, "replace", external_edit)
    with pytest.raises(ContractConflictError):
        store.update(cid, lambda text: text + "second\n")
    assert store.read(cid).text == saved.text + "external\n"


def test_local_edit_commands_and_section_selection(example, monkeypatch):
    svc, cid = example.service, example.cid
    original = svc.store.read(cid)
    path = Path(example.temp.name) / "frames.md"
    path.write_text(frame("f21a") + frame("f21b"), encoding="utf-8-sig")
    code, inserted = example._cli("contract", "insert-frame", cid, "--after", "f21", "--file", str(path))
    assert code == 0 and inserted["inserted"] == ["f21a", "f21b"]
    path.write_text(frame("f21b", "updated") + "新的备注\n", encoding="utf-8")
    code, replaced = example._cli("contract", "replace-frame", cid, "f21b", "--file", str(path))
    assert code == 0 and replaced["frames"][0]["notes"] == "新的备注"
    assert replaced["frames"][0]["title"] == "updated"
    saved = svc.store.read(cid)
    assert saved.text.startswith(original.text.split("## f22")[0])
    assert saved.text.endswith("## f22" + original.text.split("## f22")[1])
    with pytest.raises(ContractConflictError):
        svc.edit_frames(cid, "f21b", frame("f21b"), insert=False, expected_hash=original.hash)
    for insert, raw in [
        (True, frame("f22a")), (True, frame("f21a")), (True, frame("f21c") * 2),
        (False, frame("f21b")), (False, frame("f21") + frame("f22")),
        (False, "### 修改计划\n" + frame("f21")), (False, frame("f21") + "~~~positive\n"),
    ]:
        with pytest.raises(ValueError):
            svc.edit_frames(cid, "f21", raw, insert=insert)
        assert svc.store.read(cid).hash == saved.hash
    for cmd in ("show", "results", "review"):
        code, report = example._cli("contract", cmd, cid, "--section", "f20-f21")
        assert code == 0
        assert [f["id"] for f in report["frames"]] == ["f20", "f21", "f21a", "f21b"]
    assert [f["id"] for f in svc.show(cid, frames="f20-f21")["frames"]] == ["f20", "f21"]
    for bad in ["f21-f20", "../f21", "f21a", "f21-f99", ""]:
        with pytest.raises(ValueError):
            svc.show(cid, section=bad)

    calls = []

    def request(self, method, route, **kwargs):
        if method == "GET":
            assert route == f"/contracts/{cid}"
            return svc.detail(cid)
        calls.append(kwargs["json"]["frames"])
        return {"dry_run": True}

    monkeypatch.setattr(GenerationClient, "request", request)
    from tags_machine_core.cli import main

    args = ["contract", "generate", cid, "--artist", "demo", "--dry-run", "--section", "f20-f21"]
    assert main(args) == 0
    assert main([*args, "--frames", "f21b"]) == 0
    assert main([*args, "--frames", "f22"]) == 2
    assert calls == ["f20,f21,f21a,f21b", "f21b"]


def test_pack_rounds_snapshot_and_concurrent_unlock(example):
    svc, cid = example.service, example.cid
    svc.edit_frames(cid, "f21", frame("f21a"), insert=True)

    def pack(section):
        return pack_review_materials(svc, cid, kind="image", section=section)

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(pack, ["f20-f21"] * 2)
    other = pack("f22")
    assert first["target_frames"] == ["f20", "f21", "f21a"]
    assert first["context_frames"] == ["f22"]
    assert first["report_dir"] != other["report_dir"]
    assert {Path(p["suggested_report_path"]).name for p in (first, second)} == {"image_r1.md"}
    assert Path(other["suggested_report_path"]).name == "image_r1.md"
    assert first["pack_path"] == second["pack_path"]
    assert {first["reused"], second["reused"]} == {True, False}
    assert len(list(Path(first["pack_path"]).parent.parent.glob("image_r*"))) == 1
    svc.set_frame(cid, "f21", {"positive": "changed_after_dispatch"})
    svc.set_frame(cid, "f22", {"positive": "neighbor_changed"})

    def unlock(msg):
        return unlock_review_materials(svc, Path(first["pack_path"]), blind_text=msg)

    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(unlock, ["没有候选 A", "没有候选 B"])
    assert one["already_unlocked"] != two["already_unlocked"]
    assert one["blind_sha256"] == two["blind_sha256"]
    context = Path(one["context_pack_path"]).read_text(encoding="utf-8")
    assert "char_a, initial" in context
    assert "changed_after_dispatch" not in context and "neighbor_changed" not in context
    code, prompt = example._cli("contract", "pack-review", cid, "--section", "f20-f21", "--frames", "f21a")
    assert code == 0 and prompt["target_frames"] == ["f21a"]
    assert prompt["report_dir"] == first["report_dir"]
    assert Path(prompt["suggested_report_path"]).name == "prompt_r1.md"


def test_repeat_pack_tracks_candidates_context_report_and_explicit_round(example):
    svc, cid = example.service, example.cid
    frame20 = svc.detail(cid)["frames"][0]
    candidate = example._image("contract_20260101_0001", frame20, cid, "a.png")
    opts = dict(kind="image", frames="f20", section="f20-f21", sheets=True, images=[str(candidate)])

    def pack(**extra):
        return pack_review_materials(svc, cid, **{**opts, **extra})

    initial = pack()
    assert not initial["reused"]
    assert pack()["reused"]
    report = Path(initial["suggested_report_path"])
    report.write_text("review awaiting acceptance", encoding="utf-8")
    again = pack()
    assert again["report_exists"] and again["pack_path"] == initial["pack_path"]
    assert not pack(guidance="new brief")["reused"]
    assert not pack(review_round="r2")["reused"]
    assert not pack(ref_frames="f22")["reused"]
    assert not pack(force_new=True)["reused"]
    assert pack()["pack_path"] != initial["pack_path"]
    assert report.read_text(encoding="utf-8") == "review awaiting acceptance"
    svc.set_frame(cid, "f21", {"positive": "different context"})
    assert not pack()["reused"]
    example._image("contract_20260101_0001", frame20, cid, "a.png", size=(80, 100))
    assert not pack()["reused"]
    Path(pack()["pack_path"]).write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError, match="--force-new"):
        pack()
    assert not pack(force_new=True)["reused"]


def test_replayed_images_after_prompt_change_do_not_get_dispatched_again(example):
    svc, cid = example.service, example.cid
    candidate = example._image("contract_20260101_0001", svc.detail(cid)["frames"][0], cid, "a.png")
    opts = dict(kind="image", frames="f20", images=[str(candidate)])
    first = pack_review_materials(svc, cid, **opts)
    Path(first["suggested_report_path"]).write_text("reviewed", encoding="utf-8")
    svc.set_frame(cid, "f20", {"positive": "revised"})
    with pytest.raises(ValueError, match="image_r1.md"):
        pack_review_materials(svc, cid, **opts)
    new = pack_review_materials(svc, cid, **opts, force_new=True)
    assert Path(new["suggested_report_path"]).name == "image_r2.md"


def test_prompt_pack_cli_reuse_and_explicit_recheck(example):
    args = ("contract", "pack-review", example.cid, "--kind", "prompt", "--frames", "f20", "--review-round", "v2")
    code, first = example._cli(*args)
    assert code == 0 and not first["reused"]
    assert example._cli(*args)[1]["pack_path"] == first["pack_path"]
    code, other = example._cli(*args, "--force-new")
    assert code == 0 and not other["reused"] and other["pack_path"] != first["pack_path"]
