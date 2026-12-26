"""从已保存的出图快照里查找任务，筛选后才分页。"""

from typing import Any, Literal
from urllib.parse import parse_qs

from .generate_batch import GENERATE_BATCH_JOB, batch_contract_id
from .job_manager import TERMINAL_STATUSES, JobManager, JobRecord


BatchFilter = Literal["all", "failed", "resumable", "active"]
BatchSort = Literal["updated_at", "created_at"]


def _contract_id(manager: JobManager, job: JobRecord) -> str:
    if job.contract_id is not None:
        return job.contract_id
    # 旧版 Agent 任务有分镜链接，网页任务从原始请求取 ID。只缓存归属，不保留提示词。
    items = (job.result or {}).get("items") or []
    url = items[0].get("storyboard_url") if items else None
    if isinstance(url, str):
        ids = parse_qs(url.partition("#/agent?")[2]).get("contract")
        if ids:
            job.contract_id = ids[0]
            return job.contract_id
    try:
        batch = manager.request_of(job.id) if manager.has_request(job) else None
    except (OSError, ValueError):
        batch = None
    job.contract_id = batch_contract_id(batch) if isinstance(batch, dict) else ""
    return job.contract_id


def unfinished_batch(job: JobRecord) -> bool:
    if job.name != GENERATE_BATCH_JOB or job.status not in TERMINAL_STATUSES:
        return False
    items = (job.result or {}).get("items") or []
    if not items:
        return job.status != "succeeded"
    return any(item.get("status") != "succeeded" for item in items)


def _matches(job: JobRecord, terms: list[str]) -> bool:
    result = job.result or {}
    fields = [job.id, job.error, result.get("label"), result.get("kind"), result.get("output_dir")]
    for item in result.get("items") or []:
        fields.extend([item.get("label"), item.get("seed"), item.get("error")])
        if isinstance(item.get("labels"), dict):
            fields.extend(item["labels"].values())
    text = "\n".join(str(value) for value in fields if value is not None).casefold()
    return all(term in text for term in terms)


def search_batches(
    manager: JobManager,
    *,
    batch_filter: BatchFilter,
    q: str,
    since: float | None,
    before: float | None,
    sort_by: BatchSort = "updated_at",
    contract_id: str | None = None,
    oldest: bool,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    jobs = manager.list(name=GENERATE_BATCH_JOB, limit=None)
    if contract_id:
        jobs = [job for job in jobs if _contract_id(manager, job) == contract_id]
    terms = q.casefold().split()
    counts = {"all": 0, "failed": 0, "resumable": 0, "active": 0}
    matches = []
    has_active = False
    for job in jobs:
        active = job.status not in TERMINAL_STATUSES
        has_active |= active
        if since is not None and job.created_at < since:
            continue
        if before is not None and job.created_at >= before:
            continue
        if terms and not _matches(job, terms):
            continue
        items = (job.result or {}).get("items") or []
        # 一部分失败的批次，外层状态仍可能为 succeeded。
        failed = job.status == "failed" or any(item.get("status") == "failed" for item in items)
        resumable = unfinished_batch(job) and manager.has_request(job)
        flags = {"all": True, "failed": failed, "resumable": resumable, "active": active}
        for key, enabled in flags.items():
            counts[key] += int(enabled)
        if flags[batch_filter]:
            matches.append((job, resumable))
    # manager.list 已按提交时间倒序。旧版 oldest 参数仍表示最早提交。
    if oldest:
        matches.reverse()
    elif sort_by == "updated_at":
        # 继续任务后不改变提交时间，跑完后也按最近一次更新排序。
        matches.sort(key=lambda pair: pair[0].updated_at or pair[0].created_at, reverse=True)
    page = matches[offset:offset + limit]
    return {
        "contract_id": contract_id,
        "jobs": [dict(job.to_dict(), can_resume=can_resume) for job, can_resume in page],
        "counts": counts,
        "has_active": has_active,
        "oldest_at": jobs[-1].created_at if jobs else None,
    }
