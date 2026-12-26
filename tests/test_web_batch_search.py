import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tags_machine_core.web import create_app
from tags_machine_core.web.routes.jobs import router
from tags_machine_core.web.services.job_manager import JobManager, JobRecord


def save_job(root, job, *, request=True):
    (root / f"{job.id}.json").write_text(json.dumps(job.to_dict()), encoding="utf-8")
    if request:
        (root / f"{job.id}.request.json").write_text('{"items": [{"display": {}}]}', encoding="utf-8")


def test_filter_before_paging_and_find_partial_failures(tmp_path: Path):
    for i in range(105):
        save_job(tmp_path, JobRecord(
            id=f"job{i}", name="generate-batch", status="succeeded", created_at=100 + i, updated_at=101 + i,
            result={"items": [{"status": "succeeded"}]},
        ))
    save_job(tmp_path, JobRecord(
        id="old", name="generate-batch", status="succeeded", created_at=10, updated_at=11,
        result={"label": "测试契约", "items": [
            {"status": "succeeded"},
            {"status": "failed", "labels": {"frame": "f58", "artist": "XYZ"}, "seed": 123, "error": "HTTP 403"},
        ]},
    ))
    save_job(tmp_path, JobRecord(id="other", name="compare-batch", status="failed", created_at=1))
    save_job(tmp_path, JobRecord(id="missing", name="generate-batch", status="failed", created_at=20), request=False)
    save_job(tmp_path, JobRecord(
        id="stopped", name="generate-batch", status="cancelled", created_at=30,
        result={"items": [{"status": "cancelled"}]},
    ))
    app = FastAPI()
    app.include_router(router)
    manager = app.state.job_manager = JobManager(persist_dir=tmp_path)
    client = TestClient(app)
    url = "/jobs?name=generate-batch"
    assert len(client.get(url + "&limit=999").json()["jobs"]) == 100
    data = client.get(url + "&batch_filter=failed&limit=1").json()
    assert data["counts"] == {"all": 108, "failed": 2, "resumable": 2, "active": 0}
    assert data["oldest_at"] == 10
    assert data["jobs"][0]["id"] == "missing"
    assert not data["jobs"][0]["can_resume"]
    for args in ("failed&limit=1&offset=1", "all&offset=107", "resumable&oldest=true", "all&since=10&before=20",
                 "failed&q=测试契约+F58+xyz+123+http", "all&q=OLD"):
        job = client.get(url + "&batch_filter=" + args).json()["jobs"][0]
        assert job["id"] == "old"
        assert job["can_resume"] and "request" not in job
    assert manager.get("old").request is None


def test_resumed_batch_stays_first_after_finishing_and_restarting(tmp_path: Path):
    save_job(tmp_path, JobRecord(id="old", name="generate-batch", status="failed", created_at=10, updated_at=12))
    save_job(tmp_path, JobRecord(id="new", name="generate-batch", status="failed", created_at=20, updated_at=21))
    save_job(tmp_path, JobRecord(id="legacy", name="generate-batch", status="failed", created_at=30, updated_at=0))
    app = FastAPI()
    app.include_router(router)
    manager = app.state.job_manager = JobManager(persist_dir=tmp_path, persist_names={"generate-batch"})
    client = TestClient(app)

    def first(scope="all", **params):
        data = client.get("/jobs", params={
            "name": "generate-batch", "batch_filter": scope, "limit": 1, **params,
        }).json()
        return data["jobs"][0]["id"]

    assert first() == "legacy"
    manager.resume("old", lambda ctx: {"items": [{"status": "failed"}]})
    manager.wait("old", timeout=5)
    assert first() == "old"
    assert first("failed") == "old"
    assert first("resumable", sort_by="updated_at") == "old"
    assert first(offset=1) == "legacy"
    assert first(sort_by="created_at") == "legacy"
    assert first(oldest=True) == "old"
    assert first(before=15) == "old"
    assert manager.get("old").created_at == 10
    manager.resume("old", lambda ctx: {"items": [{"status": "succeeded"}]})
    manager.wait("old", timeout=5)
    app.state.job_manager = JobManager(persist_dir=tmp_path)
    assert first() == "old"
    assert first("failed") == "legacy"


def test_unreadable_old_request_does_not_queue_a_job(tmp_path: Path):
    save_job(tmp_path, JobRecord(id="bad", name="generate-batch", status="failed"))
    (tmp_path / "bad.request.json").write_text("{", encoding="utf-8")
    manager = JobManager(persist_dir=tmp_path)
    client = TestClient(create_app(job_manager=manager))
    response = client.post("/api/generate/batch/bad/resume")
    assert response.status_code == 400
    assert "原始请求文件无法读取" in response.text
    assert manager.get("bad").status == "failed"


def test_new_batch_keeps_all_old_tasks_and_requests_after_restart(tmp_path: Path):
    for i in range(205):
        save_job(tmp_path, JobRecord(
            id=f"old{i}", name="compare-batch" if i == 0 else "generate-batch", created_at=i + 1,
            status="failed" if i == 1 else "succeeded",
            result={"items": [{"status": "failed" if i == 1 else "succeeded"}]},
        ))
    manager = JobManager(persist_dir=tmp_path, persist_names={"generate-batch", "compare-batch"})
    latest = manager.submit("generate-batch", lambda ctx: {}, request={"items": ["new"]})
    manager.wait(latest.id, timeout=5)
    assert len(manager.list(limit=None)) == 206
    assert manager.has_request(latest)
    assert manager.request_of(latest.id) == {"items": ["new"]}
    assert latest.request is None
    restarted = JobManager(persist_dir=tmp_path)
    assert len(restarted.list(limit=None)) == 206
    for i in range(205):
        assert restarted.request_of(f"old{i}")["items"]


def test_missing_request_after_startup_is_removed_from_resumable_list(tmp_path: Path):
    save_job(tmp_path, JobRecord(id="lost", name="generate-batch", status="failed"))
    manager = JobManager(persist_dir=tmp_path)
    job = manager.get("lost")
    assert manager.has_request(job)
    (tmp_path / "lost.request.json").unlink()
    assert manager.request_of(job.id) is None
    assert not manager.has_request(job)


def test_contract_scope_precedes_filters_paging_counts_and_polling(tmp_path: Path):
    for number, (job_id, contract_ids) in enumerate([
        ("other", ["a-extra"]), ("custom", []), ("mixed", ["a", "b"]), ("web", ["a", "a"]),
    ], start=1):
        save_job(tmp_path, JobRecord(
            id=job_id, name="generate-batch", status="failed", created_at=number,
            result={"label": "同名契约", "items": [{"status": "failed", "label": "f58"}]},
        ))
        items = [{"compose_request": {"compose": {"contract": {"id": cid}}}} for cid in contract_ids]
        (tmp_path / f"{job_id}.request.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    save_job(tmp_path, JobRecord(
        id="agent", name="generate-batch", status="succeeded", created_at=5,
        result={"label": "改名前", "items": [{"status": "succeeded", "storyboard_url": "/#/agent?contract=a&frame=f01"}]},
    ), request=False)
    app = FastAPI()
    app.include_router(router)
    manager = app.state.job_manager = JobManager(persist_dir=tmp_path)
    manager.get("other").status = "running"
    client = TestClient(app)
    url = "/jobs?name=generate-batch&contract_id=a"
    page = client.get(url + "&limit=1&oldest=true").json()
    assert page["contract_id"] == "a"
    assert page["counts"] == {"all": 2, "failed": 1, "resumable": 1, "active": 0}
    assert not page["has_active"] and page["oldest_at"] == 4
    assert [job["id"] for job in page["jobs"]] == ["web"]
    assert client.get(url + "&oldest=true&offset=1").json()["jobs"][0]["id"] == "agent"
    assert client.get(url + "&batch_filter=failed&q=f58").json()["counts"]["all"] == 1
    assert client.get(url + "&since=6").json()["jobs"] == []
    assert client.get("/jobs?name=generate-batch&batch_filter=all").json()["counts"]["all"] == 5
