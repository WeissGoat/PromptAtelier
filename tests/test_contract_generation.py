from __future__ import annotations

import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image

from tags_machine_core.cli import main
from tags_machine_core.compose_contracts.generation import build_generation_batch
from tags_machine_core.compose_contracts.generation_client import GenerationClient
from tags_machine_core.contracts import GenerationResult
from tags_machine_core.execution import save_generated_images
from tags_machine_core.nodes.models import NodeDocument
from tags_machine_core.services.generation_reuse import GenerationReuse
from tags_machine_core.web import create_app
from tests.test_compose_contracts import TWO_CHARACTER_FRAME, make_design_root


@pytest.fixture
def setup(tmp_path):
    design = make_design_root(tmp_path)
    config = tmp_path / "config.yaml"
    output = tmp_path / "outputs"
    config.write_text(
        yaml.safe_dump(
            {
                "legacy": {"tags_machine_root": str(tmp_path), "design_root": str(design)},
                "runtime": {"output_dir": str(output), "cache_dir": str(tmp_path / "cache")},
            }
        ),
        encoding="utf-8",
    )
    generated = []

    def executor(request, options):
        generated.append(request)
        data = io.BytesIO()
        Image.new("RGB", (16, 16), "white").save(data, format="PNG")
        images = save_generated_images(
            [
                SimpleNamespace(filename="test.png", content=data.getvalue())
                for _ in range(request.params.get("n_samples", 1))
            ],
            output_dir=Path(options["output_dir"]),
            request=request,
            default_format="png",
        )
        return GenerationResult(backend=request.backend, images=images)

    app = create_app(
        config_path=config, generation_executor=executor, style_lab_dir=tmp_path / "stylelab"
    )
    artist = NodeDocument(
        kind="artist",
        id="test-style",
        name="Test Style",
        path=tmp_path / "artist",
        renderers={
            "novelai": {"model": "nai-diffusion-4-5-full", "params": {"steps": 10}},
        },
    )
    app.state.node_workspace.read_artist_node = lambda ref: artist
    app.state.generation_api.artist_loader = lambda ref: artist
    service = app.state.contract_service
    detail = service.create({"action_group": "stn_20260101_0001", "characters": ["series/char_a"]})
    detail = service.import_frames(
        detail["id"],
        """## f01 Standing
source: #1
characters: c1
size: portrait

```positive
char_a, black_hair, 1girl, standing
```

## f02 Sitting
source: #2
characters: c1

```positive
char_a, black_hair, 1girl, sitting
```
""",
    )
    return SimpleNamespace(
        app=app,
        client=TestClient(app),
        service=service,
        detail=detail,
        artist=artist,
        generated=generated,
        output=output,
    )


def submit(setup, contract_id=None, **payload):
    response = setup.client.post(
        f"/api/contracts/{contract_id or setup.detail['id']}/generate",
        json={
            "artist": "test-style",
            "frames": "f01",
            "seed": 42,
            **payload,
        },
    )
    assert response.status_code == 200, response.text
    job_id = response.json()["id"]
    setup.app.state.job_manager.wait(job_id, timeout=5)
    job = setup.app.state.job_manager.get(job_id)
    assert job.status == "succeeded", job.error
    return job.result["items"][0]


def test_requires_artist_and_preflight_does_not_generate(setup):
    url = f"/api/contracts/{setup.detail['id']}/generate"
    assert setup.client.post(url, json={}).status_code == 400
    preview = setup.client.post(
        url, json={"artist": "test-style", "frames": "f01", "dry_run": True}
    ).json()
    assert preview["total"] == 1
    assert preview["frames"][0]["render_request"]["params"]["steps"] == 10
    assert preview["frames"][0]["token_usage"]["limit"] == 512
    assert setup.generated == []
    assert setup.app.state.job_manager.list(name="generate-batch") == []


@pytest.mark.parametrize("cast", ["c1", "c1, c2"])
def test_frame_local_character_reaches_generation_with_paired_captions(setup, cast):
    body = TWO_CHARACTER_FRAME.replace("characters: c1, c2", f"characters: {cast}")
    detail = setup.service.import_frames(setup.detail["id"], body)
    batch = build_generation_batch(detail, setup.artist, {"artist": "test-style"})
    request = batch["items"][0]["compose_request"]
    assert request["compose"]["nodes"] == [
        {"role": "character", "ref": detail["sources"]["characters"]["c1"]["path"]}
    ]
    prompts = request["render"]["params"]["character_prompts"]
    assert prompts["mode"] == "explicit"
    assert prompts["captions"] == [
        {"positive": "girl, char_a, black_hair", "negative": ""},
        {"positive": "girl, char_b, pink_hair", "negative": "glasses"},
    ]


def test_frame_order_reaches_novelai_and_merged_prompts(setup):
    body = TWO_CHARACTER_FRAME.replace("c1, c2", "c1, c3, c2").replace("2girls", "3girls")
    body += "\n```positive c3\ngirl, green_hair\n```\n\n```negative c3\nhat\n```\n"
    detail = setup.service.import_frames(setup.detail["id"], body)
    response = setup.client.post(
        f"/api/contracts/{detail['id']}/generate",
        json={"artist": "test-style", "frames": "f01", "dry_run": True},
    )
    assert response.status_code == 200, response.text
    params = response.json()["frames"][0]["render_request"]["params"]
    positives = ["girl, char_a, black_hair", "girl, green_hair", "girl, char_b, pink_hair"]
    assert [c["char_caption"] for c in params["v4_prompt"]["caption"]["char_captions"]] == positives
    assert [c["char_caption"] for c in params["v4_negative_prompt"]["caption"]["char_captions"]] == [
        "", "hat", "glasses",
    ]
    merged = build_generation_batch(detail, setup.artist, {"character_prompts": "off"})
    assert merged["items"][0]["compose_request"]["compose"]["agent_result"] == {
        "positive": ", ".join(["3girls, sitting, night", *positives]),
        "negative": "hat, glasses",
    }


def test_frame_local_character_requires_positive_block_in_same_frame(setup):
    second_frame = """## f02 Solo
source: custom
characters: c1, c2

```positive
1girl, standing
```

```negative c2
glasses
```
"""
    detail = setup.service.import_frames(setup.detail["id"], TWO_CHARACTER_FRAME + "\n" + second_frame)
    errors = [issue for issue in detail["issues"] if issue["severity"] == "error"]
    assert {issue["frame_id"] for issue in errors} == {"f02"}
    assert any("characters 中的 c2" in issue["message"] for issue in errors)
    assert any(issue.get("block") == "negative c2" for issue in errors)


def test_invalid_retry_policy_fails_before_job_submission(setup):
    for url, payload in [
        ("/api/generate", {"render_request": {"backend": "novelai", "prompt": "test"}}),
        ("/api/generate/batch", {"items": [{"compose_request": {}}]}),
        (f"/api/contracts/{setup.detail['id']}/generate", {"artist": "test-style"}),
    ]:
        for invalid in [
            {"mode": "fixed", "interval_seconds": 0},
            {"mode": "fixed", "interval_seconds": True},
            {"mode": "fixed", "interval_seconds": 2, "max_attempts": 0},
        ]:
            assert setup.client.post(url, json={**payload, "retry_policy": invalid}).status_code == 400
    assert setup.app.state.job_manager.list() == []


@pytest.mark.parametrize("route", ["single", "batch", "contract"])
def test_cancel_fixed_retry_wait_via_http(setup, monkeypatch, route):
    from tags_machine_core import execution
    from tags_machine_core.web.app import _default_generation_executor

    execution.reset_novelai_throttle_state()
    policy = {"mode": "fixed", "interval_seconds": 600, "max_attempts": None}
    contract_url = f"/api/contracts/{setup.detail['id']}/generate"
    contract = {"artist": "test-style", "retry_policy": policy}
    config = setup.app.state.config
    config.novelai.access_token = "test"
    config.generation.executor = "core_novelai_client"
    setup.app.state.generation_api.generation_executor = _default_generation_executor(config)
    failed_requests = []
    waiting = threading.Event()
    wait_delay = execution._wait_novelai_delay

    def fail(self, request):
        failed_requests.append(request.prompt)
        raise RuntimeError("HTTP 429 retry after 34s")

    def wait(seconds, cancel_event):
        waiting.set()
        wait_delay(seconds, cancel_event)

    monkeypatch.setattr(execution.NovelAIClient, "generate_images", fail)
    monkeypatch.setattr(execution, "_wait_novelai_delay", wait)
    if route == "single":
        url = "/api/generate"
        payload = {"render_request": {"backend": "novelai", "prompt": "test"}, "retry_policy": policy}
    elif route == "batch":
        url = "/api/generate/batch"
        payload = build_generation_batch(setup.detail, setup.artist, contract)
    else:
        url, payload = contract_url, contract
    response = setup.client.post(url, json=payload)
    assert response.status_code == 200, response.text
    job_id = response.json()["id"]
    job_url = f"/api/jobs/{job_id}"
    manager = setup.app.state.job_manager
    try:
        assert waiting.wait(3)
        record = setup.client.get(job_url).json()
        assert record["status"] == "running"
        event = record["events"][-1]
        assert event["phase"] == "retry_wait" and event["attempt"] == 1
        assert "429" in event["last_error"]
        if route != "single":
            assert record["result"]["items"][0]["retry"]["next_retry_at"] == event["next_retry_at"]
            assert manager.request_of(job_id)["retry_policy"] == policy
    finally:
        assert setup.client.post(f"{job_url}/cancel").status_code == 200
        manager.wait(job_id, timeout=2)
        execution.reset_novelai_throttle_state()
    record = setup.client.get(job_url).json()
    assert record["status"] == "cancelled"
    assert len(failed_requests) == 1
    if route != "single":
        assert [item["status"] for item in record["result"]["items"]] == ["cancelled", "cancelled"]


def test_cross_contract_reuse_is_visible_in_results_and_keeps_original_png(setup):
    first = submit(setup)
    clone = setup.service.clone(setup.detail["id"], with_frames=True)
    second = submit(setup, clone["id"], retry_policy={"mode": "fixed", "interval_seconds": 15})
    assert len(setup.generated) == 1
    from urllib.parse import parse_qs, urlsplit

    link = urlsplit(second["storyboard_url"])
    assert link.netloc == "testserver"
    route, query = link.fragment.split("?")
    assert route == "/agent"
    assert parse_qs(query) == {"contract": [clone["id"]], "view": ["board"], "frame": ["f01"]}
    assert second["cache_hit"] is True
    assert second["images"] == first["images"]
    results = setup.service.results(clone["id"])["frames"]["f01"]
    assert results[0]["current"] and results[0]["reused"]
    assert results[0]["path"] == first["images"][0]["path"]
    assert setup.service._png_contract_info(Path(results[0]["path"]))["id"] == setup.detail["id"]
    report = setup.client.get(f"/api/contracts/{clone['id']}/results")
    assert report.status_code == 200
    assert report.json()["frames"]["f01"][0]["current"]


def test_contract_image_index_survives_restart_and_tracks_file_changes(setup, monkeypatch):
    from tags_machine_core.compose_contracts import service as service_module

    submit(setup)
    contract_id = setup.detail["id"]
    before = setup.service.results(contract_id)
    path = Path(before["frames"]["f01"][0]["path"])
    restarted = service_module.ContractService(
        root=setup.service.store.root, design_root=setup.service.design_root, output_dir=setup.output,
    )
    reads = []
    read = service_module.read_png_text_chunks

    def counted_read(image):
        reads.append(image)
        return read(image)

    monkeypatch.setattr(service_module, "read_png_text_chunks", counted_read)
    assert restarted.results(contract_id) == before
    assert reads == []
    new_path = path.with_name("new.png")
    new_path.write_bytes(path.read_bytes())
    path.write_bytes(b"replaced")
    images = restarted.results(contract_id)["frames"]["f01"]
    assert [item["path"] for item in images] == [str(new_path)]
    assert set(reads) == {path, new_path}
    new_path.unlink()
    assert restarted.results(contract_id)["frames"] == {}


@pytest.mark.parametrize("source", ["embedded", "history", "submitted"])
def test_restore_selected_image_prompts(setup, monkeypatch, source):
    from tags_machine_core.web.routes import contracts as routes

    cid = setup.detail["id"]
    original = {"positive": "char_a, black_hair,\n1girl, standing", "negative": "fog"}
    if source == "embedded":
        original["positive c1"] = "char_a, standing"
    detail = setup.service.save_frame(cid, "f01", original, expected_hash=setup.detail["file"]["hash"])
    if source != "embedded":
        def legacy(*args):
            batch = build_generation_batch(*args)
            for item in batch["items"]:
                del item["compose_request"]["compose"]["contract"]["prompts"]
            return batch
        monkeypatch.setattr(routes, "build_generation_batch", legacy)
    submit(setup, negative="extra")
    if source != "history":
        setup.service.store.history = None
    edited = setup.service.save_frame(cid, "f01", {"positive": "new"}, expected_hash=detail["file"]["hash"])
    image = setup.service.results(cid)["frames"]["f01"][0]
    assert not image["current"]
    url = f"/api/contracts/{cid}/frames/f01/image-prompts"
    params = {key: image[key] for key in ("path", "run", "prompt_hash")}
    response = setup.client.get(url, params=params)
    assert response.status_code == 200, response.text
    expected = ({"positive": "char_a, black_hair, 1girl, standing", "negative": "fog, extra"}
                if source == "submitted" else original)
    assert response.json() == {"source": "submitted" if source == "submitted" else "contract", "prompts": expected}
    assert setup.service.store.read(cid).hash == edited["file"]["hash"]
    assert setup.client.get(url, params={**params, "run": "wrong"}).status_code == 404
    if source == "submitted":
        monkeypatch.setattr(setup.app.state.job_manager, "list", lambda **kwargs: [])
        assert setup.client.get(url, params=params).status_code == 404


def test_cache_survives_restart_and_force_generates_again(setup):
    submit(setup)
    setup.app.state.generation_reuse = GenerationReuse(setup.output)
    assert submit(setup)["cache_hit"]
    assert not submit(setup, skip_duplicates=False)["cache_hit"]
    assert len(setup.generated) == 2


def test_restored_submission_syncs_all_version_images_after_save_and_restart(setup, monkeypatch):
    from tags_machine_core.compose_contracts.service import ContractService
    from tags_machine_core.web.routes import contracts as routes

    cid = setup.detail["id"]
    url = f"/api/contracts/{cid}"
    frame_url = url + "/frames/f01"

    def legacy(*args):
        batch = build_generation_batch(*args)
        for item in batch["items"]:
            del item["compose_request"]["compose"]["contract"]["prompts"]
        return batch

    monkeypatch.setattr(routes, "build_generation_batch", legacy)
    monkeypatch.setattr(setup.service.store.history, "revisions", lambda *_: ())
    def save(prompts):
        response = setup.client.put(frame_url, json={"prompts": prompts, "hash": setup.service.store.read(cid).hash})
        assert response.status_code == 200, response.text
        return response.json()

    original = save({"positive": "char_a, black_hair,\n1girl, standing"})
    submit(setup, nt=2)
    newer = save({"positive": "char_a, black_hair, 1girl, sitting"})
    submit(setup)
    images = setup.client.get(url + "/results").json()["frames"]["f01"]
    old = [image for image in images if not image["current"]]
    assert len(old) == 2
    preview = setup.client.get(frame_url + "/image-prompts", params={
        key: old[0][key] for key in ("run", "path", "prompt_hash")
    }).json()
    assert preview["source"] == "submitted"
    restored = save(preview["prompts"])
    assert restored["frames"][0]["prompt_hash"] != original["frames"][0]["prompt_hash"]

    def current(results):
        return {image["path"] for image in results["frames"]["f01"] if image["current"]}

    expected = {image["path"] for image in old}
    assert current(setup.client.get(url + "/results").json()) == expected
    reopened = ContractService(root=setup.service.store.root, output_dir=setup.output, design_root=setup.service.design_root)
    assert current(reopened.results(cid, restored)) == expected
    file = setup.service.store.read(cid)
    setup.service.store.write(cid, file.text.replace("size: portrait", "size: landscape"), expected_hash=file.hash)
    assert not current(reopened.results(cid))
    setup.service.store.write(cid, file.text)
    save({"negative": "different"})
    assert not current(setup.client.get(url + "/results").json())
    save({"negative": "", **newer["frames"][0]["prompts"]})
    assert current(reopened.results(cid)) == {image["path"] for image in images if image["current"]}


def test_old_image_without_job_matches_sibling_png_including_negative_and_characters(setup, monkeypatch):
    from PIL.PngImagePlugin import PngInfo
    from tags_machine_core.verification.image_params import read_png_text_chunks

    cid = setup.detail["id"]
    submit(setup)
    image = setup.service.results(cid)["frames"]["f01"][0]
    path = Path(image["path"])
    old_path = setup.output / "contract_old" / "f01" / "old.png"
    old_path.parent.mkdir(parents=True)
    trace = json.loads(read_png_text_chunks(path)["tags_machine_core"])
    trace["contract"].pop("prompts")

    def write(target, caption):
        info = PngInfo()
        info.add_text("tags_machine_core", json.dumps(trace))
        info.add_text("Comment", json.dumps({"prompt": "final styled prompt", "uc": "style negative",
                      "v4_negative_prompt": {"caption": {"char_captions": [caption]}}}))
        Image.new("RGB", (16, 16)).save(target, pnginfo=info)

    write(path, "first")
    write(old_path, "different")
    # Simulate pre-archive contracts, retaining the history database for recovered submissions.
    monkeypatch.setattr(setup.service.store.history, "revisions", lambda *_: ())
    url = f"/api/contracts/{cid}/frames/f01/image-prompts"
    params = {"run": "contract_old", "path": str(old_path), "prompt_hash": image["prompt_hash"]}
    assert setup.client.get(url, params=params).status_code == 404
    write(old_path, "first")
    response = setup.client.get(url, params=params)
    assert response.status_code == 200, response.text
    assert response.json() == {"source": "matched_submission", "prompts": {
        "positive": setup.detail["frames"][0]["submit"]["positive"], "negative": "",
    }}
    monkeypatch.setattr(setup.app.state.job_manager, "list", lambda **kwargs: [])
    assert setup.client.get(url, params=params).json() == response.json()


@pytest.mark.parametrize(
    "change",
    [
        {"seed": 43},
        {"negative": "lowres"},
        {"nt": 2},
        {"size": "square"},
        {"character_prompts": "off"},
    ],
)
def test_effective_parameter_changes_must_generate(setup, change):
    submit(setup)
    assert not submit(setup, **change)["cache_hit"]
    assert len(setup.generated) == 2


def test_style_parameter_change_invalidates_cache(setup):
    submit(setup)
    setup.artist.renderers["novelai"]["params"]["steps"] = 12
    assert not submit(setup)["cache_hit"]
    assert len(setup.generated) == 2


def test_failed_or_incomplete_generation_never_becomes_a_cache_hit(setup):
    executor = setup.app.state.generation_api.generation_executor
    for failing in (True, False):

        def bad(request, options, failing=failing):
            if failing:
                raise RuntimeError("temporary backend failure")
            return GenerationResult(backend=request.backend)

        setup.app.state.generation_api.generation_executor = bad
        response = setup.client.post(
            f"/api/contracts/{setup.detail['id']}/generate",
            json={
                "artist": "test-style",
                "frames": "f01",
                "seed": 42,
            },
        )
        setup.app.state.job_manager.wait(response.json()["id"], timeout=5)
        assert not list((setup.output / ".web" / "generation_cache").glob("*.json"))
    setup.app.state.generation_api.generation_executor = executor
    assert not submit(setup)["cache_hit"]
    assert submit(setup)["cache_hit"]


def test_comfyui_workflow_and_target_are_part_of_reuse_identity(setup):
    from tests.test_multi_backend_renderers import _artist_node

    setup.artist.renderers = {"comfyui": _artist_node().renderers["comfyui"]}
    first = submit(setup, seed=None)
    assert first["cache_hit"] is False
    assert submit(setup, seed=None)["cache_hit"]
    assert not submit(setup, seed=None, comfyui_target="another-server")["cache_hit"]
    setup.artist.renderers["comfyui"]["workflow_json"]["3"]["inputs"]["steps"] = 35
    assert not submit(setup, seed=None)["cache_hit"]
    assert len(setup.generated) == 3


def test_random_settings_reuse_and_missing_images_regenerate(setup):
    first = submit(setup, frames="f02", seed=None)
    second = submit(setup, frames="f02", seed=-1)
    assert second["cache_hit"]
    Path(first["images"][0]["path"]).unlink()
    assert not submit(setup, frames="f02", seed=None)["cache_hit"]
    assert len(setup.generated) == 2


def test_same_parameters_in_parallel_pay_for_one_generation(setup):
    barrier = threading.Barrier(2)

    def run():
        barrier.wait(timeout=5)
        return submit(setup)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run(), range(2)))
    assert len(setup.generated) == 1
    assert sum(bool(r["cache_hit"]) for r in results) == 1


def test_web_batch_uses_same_cache_as_agent_and_can_force(setup):
    first = submit(setup)
    raw = build_generation_batch(
        setup.detail, setup.artist, {"artist": "test-style", "frames": "f01", "seed": 42}
    )
    response = setup.client.post("/api/generate/batch", json=raw)
    assert response.status_code == 200
    job_id = response.json()["id"]
    setup.app.state.job_manager.wait(job_id, timeout=5)
    item = setup.app.state.job_manager.get(job_id).result["items"][0]
    assert item["cache_hit"] and item["images"] == first["images"]
    page = setup.client.get("/api/jobs", params={"name": "generate-batch", "contract_id": setup.detail["id"]}).json()
    assert len(page["jobs"]) == 2
    assert all(job["contract_id"] == setup.detail["id"] for job in page["jobs"])


def test_preview_rejects_invalid_frame_or_parameters_before_queueing(setup):
    url = f"/api/contracts/{setup.detail['id']}/generate"
    for values in (
        {"frames": "f99"},
        {"nt": 0},
        {"size": "banana"},
        {"width": 65},
        {"nt": None},
        {"frames": []},
    ):
        assert setup.client.post(url, json={"artist": "test-style", **values}).status_code == 400
    assert not setup.generated


def test_final_length_gate_is_checked_before_generation(setup, monkeypatch):
    monkeypatch.setattr(
        "tags_machine_core.web.routes.contracts.render_request_token_usage",
        lambda _: {"over": True, "total": 600, "limit": 512},
    )
    url = f"/api/contracts/{setup.detail['id']}/generate"
    payload = {"artist": "test-style", "frames": "f01"}
    assert setup.client.post(url, json=payload).status_code == 400
    assert setup.client.post(url, json={**payload, "dry_run": True}).json()["frames"][0][
        "token_usage"
    ]["over"]
    assert not setup.generated
    submit(setup, allow_over_limit=True)


def test_character_blocks_merge_only_for_backends_without_character_prompts(setup):
    detail = deepcopy(setup.detail)
    frame = detail["frames"][0]
    frame["character_prompts"] = [
        {"id": "c1", "positive": "girl, char_a", "negative": "red_glasses"}
    ]
    params = {"artist": "test-style", "frames": "f01", "negative": "lowres"}
    novelai = build_generation_batch(detail, setup.artist, params)["items"][0]["compose_request"]
    assert (
        novelai["render"]["params"]["character_prompts"]["captions"][0]["positive"]
        == "girl, char_a"
    )
    comfy = setup.artist.model_copy(update={"renderers": {"comfyui": {}}})
    merged = build_generation_batch(detail, comfy, params)["items"][0]["compose_request"]
    assert merged["compose"]["agent_result"]["positive"].endswith("girl, char_a")
    assert merged["compose"]["agent_result"]["negative"] == "red_glasses, lowres"
    assert "character_prompts" not in merged["render"]["params"]


def test_cli_generates_and_returns_image_paths_without_browser(setup, monkeypatch):
    def request(client, method, path, **kwargs):
        response = setup.client.request(method, "/api" + path, **kwargs)
        assert response.status_code == 200, response.text
        return response.json()

    monkeypatch.setattr(GenerationClient, "request", request)
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(
            [
                "contract",
                "generate",
                setup.detail["id"],
                "--artist",
                "test-style",
                "--frames",
                "f01",
                "--wait",
            ]
        )
    result = json.loads(out.getvalue())
    assert code == 0 and result["status"] == "succeeded"
    assert Path(result["result"]["items"][0]["images"][0]["path"]).is_file()
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(["contract", "job", result["id"]])
    assert code == 0
    assert json.loads(out.getvalue())["id"] == result["id"]


def test_cli_timeout_and_partial_failure_have_nonzero_exit_codes(monkeypatch):
    monkeypatch.setattr(
        GenerationClient,
        "job",
        lambda *a, **kw: {
            "status": "succeeded",
            "result": {"counts": {"failed": 1}},
        },
    )
    with redirect_stdout(io.StringIO()):
        assert main(["contract", "job", "demo"]) == 1
    monkeypatch.setattr(
        GenerationClient, "job", lambda *a, **kw: {"status": "running", "wait_timed_out": True}
    )
    with redirect_stdout(io.StringIO()):
        assert main(["contract", "job", "demo", "--wait", "--timeout", "0"]) == 1


def test_frame_pacing_defaults_and_overrides(setup):
    from tags_machine_core.compose_contracts.generation import resolve_frame_pacing

    assert resolve_frame_pacing(1) == (0.0, 0.0)
    assert resolve_frame_pacing(2) == (1.0, 1.0)
    assert resolve_frame_pacing(2, frame_interval=0) == (0.0, 0.0)
    assert resolve_frame_pacing(2, frame_interval=1.5, frame_interval_jitter=0.5) == (1.5, 0.5)

    res_single = setup.client.post(
        f"/api/contracts/{setup.detail['id']}/generate",
        json={"artist": "test-style", "frames": "f01,f02", "nt": 1, "dry_run": True},
    ).json()
    assert res_single["frame_interval"] == 0.0
    assert res_single["frame_interval_jitter"] == 0.0

    res_multi = setup.client.post(
        f"/api/contracts/{setup.detail['id']}/generate",
        json={"artist": "test-style", "frames": "f01,f02", "nt": 2, "dry_run": True},
    ).json()
    assert res_multi["frame_interval"] == 1.0
    assert res_multi["frame_interval_jitter"] == 1.0


def test_run_generate_batch_paces_between_generated_frames_only(setup):
    from tags_machine_core.web.services.generate_batch import run_generate_batch, validate_generate_batch
    from tags_machine_core.web.services.output_paths import resolve_batch_output_dirs

    raw = build_generation_batch(
        setup.detail,
        setup.artist,
        {"artist": "test-style", "frames": "f01,f02", "nt": 2, "seed": 42},
    )
    batch = resolve_batch_output_dirs(setup.output, validate_generate_batch(raw))

    sleeps: list[float] = []
    events: list[tuple[str, dict]] = []

    class DummyCtx:
        cancel_requested = False

        def set_result(self, result):
            self.result = result

        def emit(self, event_type, payload):
            events.append((event_type, payload))

    final = run_generate_batch(
        setup.app.state.generation_api,
        batch,
        DummyCtx(),
        reuse=setup.app.state.generation_reuse,
        sleep=sleeps.append,
        jitter_fn=lambda lo, hi: 0.4,
    )
    assert final["counts"]["succeeded"] == 2
    assert sleeps == [1.4]
    assert any(et == "batch_pacing_wait" and pl["wait_seconds"] == 1.4 for et, pl in events)

    # 第二次完全命中复用缓存，不应再等待
    sleeps.clear()
    final_cached = run_generate_batch(
        setup.app.state.generation_api,
        batch,
        DummyCtx(),
        reuse=setup.app.state.generation_reuse,
        sleep=sleeps.append,
        jitter_fn=lambda lo, hi: 0.4,
    )
    assert final_cached["counts"]["succeeded"] == 2
    assert sleeps == []


def test_cli_generate_forwards_frame_interval_options(setup, monkeypatch):
    def request(self, method, path, **kwargs):
        resp = setup.client.request(method, f"/api{path}", **kwargs)
        assert resp.status_code == 200, resp.text
        return resp.json()

    monkeypatch.setattr(GenerationClient, "request", request)
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(
            [
                "contract",
                "generate",
                setup.detail["id"],
                "--artist",
                "test-style",
                "--frames",
                "f01,f02",
                "--nt",
                "2",
                "--dry-run",
            ]
        )
    assert code == 0
    payload = json.loads(out.getvalue())
    assert payload["frame_interval"] == 1.0
    assert payload["frame_interval_jitter"] == 1.0
    assert "retry_policy" not in payload

    out = io.StringIO()
    with redirect_stdout(out):
        code = main(
            [
                "contract",
                "generate",
                setup.detail["id"],
                "--artist",
                "test-style",
                "--frames",
                "f01,f02",
                "--nt",
                "2",
                "--frame-interval",
                "0",
                "--retry-every",
                "15",
                "--max-attempts",
                "5",
                "--dry-run",
            ]
        )
    assert code == 0
    payload = json.loads(out.getvalue())
    assert payload["frame_interval"] == 0.0
    assert payload["retry_policy"] == {"mode": "fixed", "interval_seconds": 15, "max_attempts": 5}
    assert payload["frame_interval_jitter"] == 0.0


def test_dry_run_sanitizes_large_vibe_base64_and_locked_frame_blocks_generate(setup):
    # 在画风中注入模拟 50KB vibe base64，dry_run 应截断而不是原样回吐
    big_b64 = "A" * 50000
    setup.artist.renderers["novelai"]["params"]["reference_image_multiple"] = [big_b64]
    url = f"/api/contracts/{setup.detail['id']}/generate"
    preview = setup.client.post(
        url, json={"artist": "test-style", "frames": "f01", "dry_run": True}
    ).json()
    raw_size = len(json.dumps(preview, ensure_ascii=False))
    assert raw_size < 10000
    ref_val = preview["frames"][0]["render_request"]["params"]["reference_image_multiple"][0]
    assert "truncated, chars=50000" in ref_val
    assert preview["frames"][0]["render_request"]["params"]["steps"] == 10

    # 锁定 f01 后，默认生图被拒绝；传 allow_locked=True 放行
    setup.service.set_frames_locked(setup.detail["id"], frames="f01", locked=True)
    blocked = setup.client.post(url, json={"artist": "test-style", "frames": "f01", "dry_run": True})
    assert blocked.status_code == 400
    assert "已锁定帧" in blocked.text

    allowed = setup.client.post(
        url, json={"artist": "test-style", "frames": "f01", "dry_run": True, "allow_locked": True}
    )
    assert allowed.status_code == 200


def test_job_wait_timeout_includes_still_running_hint(monkeypatch):
    client = GenerationClient("http://127.0.0.1:53211")
    monkeypatch.setattr(client, "request", lambda method, path, **kw: {"id": "abc123", "status": "running"})
    res = client.job("abc123", wait=True, timeout=0)
    assert res["wait_timed_out"] is True
    assert res["still_running"] is True
    assert "不要" in res["hint"] or "切勿" in res["hint"]
