from __future__ import annotations

import json
import time

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from tags_machine_core.web.errors import ApiError
from tags_machine_core.web.services.batch_search import BatchFilter, BatchSort, search_batches
from tags_machine_core.web.services.generate_batch import GENERATE_BATCH_JOB
from tags_machine_core.web.services.job_manager import JobManager


router = APIRouter()


def _manager(request: Request) -> JobManager:
    return request.app.state.job_manager


@router.get("/jobs")
def list_jobs(
    request: Request,
    name: str | None = None,
    limit: int = 20,
    offset: int = 0,
    batch_filter: BatchFilter | None = None,
    contract_id: str | None = None,
    q: str = "",
    since: float | None = None,
    before: float | None = None,
    sort_by: BatchSort = "updated_at",
    oldest: bool = False,
) -> dict:
    limit = max(1, min(limit, 100))
    if name == GENERATE_BATCH_JOB and (batch_filter is not None or contract_id):
        return search_batches(
            _manager(request), batch_filter=batch_filter or "all", contract_id=contract_id, q=q, since=since, before=before,
            sort_by=sort_by, oldest=oldest, offset=max(0, offset), limit=limit,
        )
    jobs = _manager(request).list(name=name, limit=limit)
    return {"jobs": [job.to_dict() for job in jobs]}


@router.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request) -> dict:
    try:
        return _manager(request).get(job_id).to_dict()
    except KeyError as exc:
        raise ApiError(
            code="job_not_found",
            message=f"Job not found: {job_id}",
            status_code=404,
        ) from exc


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request) -> dict:
    try:
        return _manager(request).cancel(job_id).to_dict()
    except KeyError as exc:
        raise ApiError(
            code="job_not_found",
            message=f"Job not found: {job_id}",
            status_code=404,
        ) from exc


@router.get("/jobs/{job_id}/events")
def job_events(job_id: str, request: Request) -> StreamingResponse:
    manager = _manager(request)
    try:
        manager.get(job_id)
    except KeyError as exc:
        raise ApiError(
            code="job_not_found",
            message=f"Job not found: {job_id}",
            status_code=404,
        ) from exc

    def stream():
        last_index = 0
        while True:
            job = manager.get(job_id)
            events = job.events[last_index:]
            for event in events:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            last_index += len(events)
            if job.status in {"succeeded", "failed", "cancelled"}:
                break
            time.sleep(0.1)

    return StreamingResponse(stream(), media_type="text/event-stream")
