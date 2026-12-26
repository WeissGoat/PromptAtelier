from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from tags_machine_core.contracts import FixedRetryPolicy
from tags_machine_core.web.errors import ApiError
from tags_machine_core.web.routes.compose import _validate_prompt_policy_override
from tags_machine_core.web.services.generate_batch import (
    GENERATE_BATCH_JOB,
    attach_random_selections,
    batch_contract_id,
    batch_queue_key,
    run_generate,
    run_generate_batch,
    validate_generate_batch,
)
from tags_machine_core.web.services.output_paths import resolve_batch_output_dirs, resolve_output_dir


router = APIRouter()


def _output_root(request: Request):
    return request.app.state.config.runtime.output_dir


@router.post("/generate")
def generate(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    manager = request.app.state.job_manager
    api = request.app.state.generation_api
    try:
        prepared = attach_random_selections(payload)
    except ValueError as exc:
        raise ApiError(
            code="invalid_random_selections",
            message=str(exc),
            status_code=400,
        ) from exc
    if prepared.get("retry_policy") is not None:
        try:
            policy = FixedRetryPolicy.model_validate(prepared["retry_policy"])
            render = prepared.get("render_request") or prepared.get("request")
            policy.check_backend(render.get("backend") if isinstance(render, dict) else None)
            prepared = {**prepared, "retry_policy": policy.model_dump()}
        except ValueError as exc:
            raise ApiError(code="invalid_retry_policy", message=str(exc), status_code=400) from exc
    try:
        output_dir = resolve_output_dir(_output_root(request), prepared.get("output_dir"))
    except ValueError as exc:
        raise ApiError(code="invalid_output_dir", message=str(exc), status_code=400) from exc
    if output_dir is not None:
        prepared = {**prepared, "output_dir": output_dir}

    def worker(ctx):
        return run_generate(api, prepared, ctx.emit, ctx=ctx)

    try:
        job = manager.submit("generate", worker)
    except ValueError as exc:
        raise ApiError(
            code="generate_failed",
            message=str(exc),
            status_code=400,
        ) from exc
    return job.to_dict()


@router.post("/generate/batch")
def generate_batch(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    """后台批量出图：浏览器把逐项的 compose 请求一次交给后端，关掉网页也会跑完。"""
    manager = request.app.state.job_manager
    api = request.app.state.generation_api
    try:
        batch = resolve_batch_output_dirs(_output_root(request), validate_generate_batch(payload))
        for item in batch["items"]:
            _validate_prompt_policy_override(item["compose_request"])
    except ValueError as exc:
        raise ApiError(
            code="invalid_generate_batch",
            message=str(exc),
            status_code=400,
        ) from exc

    def worker(ctx):
        return run_generate_batch(api, batch, ctx, reuse=request.app.state.generation_reuse)

    return manager.submit(
        GENERATE_BATCH_JOB,
        worker,
        request=batch,
        contract_id=batch_contract_id(batch),
        queue_key=batch_queue_key(batch),
    ).to_dict()


@router.post("/generate/batch/{job_id}/resume")
def resume_generate_batch(job_id: str, request: Request) -> dict[str, Any]:
    """被停止、失败或后端重启打断的批量任务：在原任务里接着跑没成功的项，图片还写回原目录。"""
    manager = request.app.state.job_manager
    api = request.app.state.generation_api
    try:
        job = manager.get(job_id)
        batch = manager.request_of(job_id)
    except (OSError, ValueError) as exc:
        raise ApiError(
            code="job_not_resumable",
            message="原始请求文件无法读取，无法继续这个任务。",
            status_code=400,
        ) from exc
    except KeyError as exc:
        raise ApiError(code="job_not_found", message=f"Job not found: {job_id}", status_code=404) from exc
    if job.name != GENERATE_BATCH_JOB or not isinstance(batch, dict):
        raise ApiError(
            code="job_not_resumable",
            message="这个任务没有保存原始请求，无法继续。",
            status_code=400,
        )
    previous = job.result if isinstance(job.result, dict) else None
    items = (previous or {}).get("items") or []
    if items and all(isinstance(item, dict) and item.get("status") == "succeeded" for item in items):
        raise ApiError(code="job_not_resumable", message="这个任务的每一项都已经成功。", status_code=409)

    def worker(ctx):
        return run_generate_batch(api, batch, ctx, previous=previous, reuse=request.app.state.generation_reuse)

    try:
        return manager.resume(job_id, worker, queue_key=batch_queue_key(batch)).to_dict()
    except ValueError as exc:
        raise ApiError(code="job_not_resumable", message=str(exc), status_code=409) from exc
