"""Agent 拼接契约的 Web 接口（docs/agent_compose_contract_spec_v1.md §10）。"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Request
from pydantic import ValidationError

from tags_machine_core.compose_contracts import ContractConflictError, ContractService
from tags_machine_core.compose_contracts.generation import (
    ContractGenerationOptions,
    build_generation_batch,
)
from tags_machine_core.compose_contracts.storyboard import storyboard_url
from tags_machine_core.compose_contracts.parser import ContractParseError
from tags_machine_core.json_tools import sanitize_json_for_display
from tags_machine_core.prompt_tokens import render_request_token_usage
from tags_machine_core.web.errors import ApiError
from tags_machine_core.web.services.contract_prompt_recovery import recover_submission
from tags_machine_core.web.services.generate_batch import (
    GENERATE_BATCH_JOB,
    batch_queue_key,
    run_generate_batch,
    validate_generate_batch,
)
from tags_machine_core.web.services.output_paths import resolve_batch_output_dirs

router = APIRouter()


def _service(request: Request) -> ContractService:
    return request.app.state.contract_service


@router.post("/contracts/{contract_id}/generate")
def generate_contract(contract_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    """Agent 的出图入口；dry_run 只预检，实际执行沿用 Web 的持久后台任务。"""

    def prepare():
        artist_ref = str(payload.get("artist") or "").strip()
        if not artist_ref:
            raise ValueError("请先询问用户指定画风，然后传入 artist；不会自动选择画风")
        settings = ContractGenerationOptions.model_validate(payload).model_dump()
        artist = request.app.state.node_workspace.read_artist_node(artist_ref)
        detail = _service(request).detail(contract_id)
        raw = build_generation_batch(detail, artist, settings)
        batch = resolve_batch_output_dirs(
            request.app.state.config.runtime.output_dir, validate_generate_batch(raw),
        )
        previews = []
        for item in batch["items"]:
            plan = request.app.state.generation_api.resolve_compose_render_plan(item["compose_request"])
            if plan.get("status") != "ready" or not plan.get("render_request"):
                raise ValueError("契约帧尚未完成提示词拼接")
            usage = render_request_token_usage(plan["render_request"])
            previews.append({
                "frame_id": item["display"]["labels"]["frame"],
                "token_usage": usage,
                "render_request": sanitize_json_for_display(plan["render_request"]),
            })
        over = [p["frame_id"] for p in previews if (p["token_usage"] or {}).get("over")]
        if over and not settings["dry_run"] and not settings["allow_over_limit"]:
            raise ValueError("最终提示词超限：" + ", ".join(over) + "；请精简或显式传 allow_over_limit")
        return batch, previews, settings

    batch, previews, settings = _call(prepare)
    if settings["dry_run"]:
        return {
            "dry_run": True,
            "total": len(batch["items"]),
            "output_dir": batch["output_dir"],
            "frames": previews,
            "skip_duplicates": settings["skip_duplicates"],
            "frame_interval": batch["frame_interval"],
            "frame_interval_jitter": batch["frame_interval_jitter"],
            **({"retry_policy": batch["retry_policy"]} if "retry_policy" in batch else {}),
        }

    for item in batch["items"]:
        frame = item["display"]["labels"]["frame"]
        item["display"]["storyboard_url"] = storyboard_url(str(request.base_url), contract_id, frame)

    def worker(ctx):
        return run_generate_batch(
            request.app.state.generation_api, batch, ctx,
            reuse=request.app.state.generation_reuse,
        )

    return request.app.state.job_manager.submit(
        GENERATE_BATCH_JOB,
        worker,
        request=batch,
        contract_id=contract_id,
        queue_key=batch_queue_key(batch),
    ).to_dict()


def _call(operation):
    try:
        return operation()
    except ContractConflictError as exc:
        raise ApiError(
            code="contract_conflict",
            message=str(exc),
            status_code=409,
            details={"current_hash": exc.current_hash},
        ) from exc
    except (FileNotFoundError, KeyError) as exc:
        raise ApiError(code="contract_not_found", message=str(exc).strip("'\""), status_code=404) from exc
    except FileExistsError as exc:
        raise ApiError(code="contract_exists", message=str(exc), status_code=409) from exc
    except (ContractParseError, ValueError, ValidationError) as exc:
        raise ApiError(code="contract_invalid", message=str(exc), status_code=400) from exc


@router.get("/formats")
def list_formats(request: Request) -> dict[str, Any]:
    return {"schema": "tags-machine-core.web.prompt-formats/v1", "formats": _service(request).formats()}


@router.get("/contracts/action-groups")
def list_action_groups(request: Request, q: str | None = None) -> dict[str, Any]:
    return {"groups": _service(request).action_groups(q)}


@router.get("/contracts/action-groups/detail")
def action_group_detail(ref: str, request: Request) -> dict[str, Any]:
    return _call(lambda: _service(request).action_group(ref))


@router.get("/contracts")
def list_contracts(
    request: Request,
    node: str | None = None,
    format: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    items = _service(request).list(node=node, status=status, target_format=format)
    return {"schema": "tags-machine-core.web.contract-list/v1", "contracts": items, "now": time.time()}


@router.get("/contracts/index")
def contracts_index(request: Request, since: float = 0) -> dict[str, Any]:
    """§5.5：只返回修改时间晚于 since 的契约；前端每 5 秒轮询一次。"""
    service = _service(request)
    now = time.time()
    return {"changed": service.store.changed_since(since), "ids": service.store.list_ids(), "now": now}


@router.post("/contracts/refresh")
def refresh_contracts(request: Request, pull: int = 0) -> dict[str, Any]:
    service = _service(request)
    report: dict[str, Any] | None = None
    if pull:
        from tags_machine_core.web.category_view import git_pull_ff_only

        report = git_pull_ff_only(service.sources.action_root)
    return {"pull": report, "contracts": service.list(), "now": time.time()}


@router.post("/contracts")
def create_contract(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    return _call(lambda: _service(request).create(payload))


@router.get("/contracts/{contract_id}")
def get_contract(contract_id: str, request: Request) -> dict[str, Any]:
    return _call(lambda: _service(request).detail(contract_id))


@router.get("/contracts/{contract_id}/preview")
def preview_contract(contract_id: str, request: Request, frame: str | None = None) -> dict[str, Any]:
    return _call(lambda: _service(request).preview(contract_id, frame))


@router.post("/contracts/{contract_id}/clone")
def clone_contract(contract_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    expected = payload.get("hash")
    fields = {key: payload[key] for key in ("title", "requirements", "slug") if key in payload}
    if (not isinstance(expected, str) or not expected or payload.get("with_frames", True) is not True
            or any(not isinstance(value, str) for value in fields.values())):
        raise ApiError(code="contract_invalid", message="派生需要来源文件 hash 和完整帧", status_code=400)
    return _call(lambda: _service(request).clone(contract_id, fields, with_frames=True, expected_hash=expected))


@router.put("/contracts/{contract_id}/history-link")
def link_contract_history(contract_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    frames = payload.get("frames")
    if (not isinstance(frames, list) or not all(isinstance(fid, str) for fid in frames)
            or not all(isinstance(payload.get(k), str) and payload[k] for k in ("source", "hash", "source_hash"))):
        raise ApiError(code="contract_invalid", message="需要来源契约、双方文件 hash 和沿用的帧号列表", status_code=400)
    return _call(lambda: _service(request).link_history(
        contract_id, payload["source"], frames, expected_hash=payload["hash"],
        source_hash=payload["source_hash"], dry_run=bool(payload.get("dry_run")),
    ))


@router.get("/contracts/{contract_id}/prompt")
def contract_prompt(contract_id: str, request: Request, kind: str = "tools") -> dict[str, Any]:
    return _call(lambda: _service(request).prompt(contract_id, kind))


@router.post("/contracts/{contract_id}/import")
def import_contract_frames(contract_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    text = str(payload.get("text") or "")
    return _call(lambda: _service(request).import_frames(contract_id, text, expected_hash=payload.get("hash")))


@router.post("/contracts/{contract_id}/import/preview")
def preview_contract_import(contract_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    return _call(lambda: _service(request).preview_import(contract_id, str(payload.get("text") or ""),
                                                          str(payload.get("hash") or "")))


@router.put("/contracts/{contract_id}/requirements")
def save_contract_requirements(contract_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    requirements = payload.get("requirements")
    expected = payload.get("hash")
    if not isinstance(requirements, str) or not isinstance(expected, str):
        raise ApiError(code="contract_invalid", message="需要定制要求和契约文件 hash", status_code=400)
    return _call(lambda: _service(request).save_requirements(contract_id, requirements, expected_hash=expected))


@router.put("/contracts/{contract_id}/frames/{frame_id}")
def save_contract_frame(contract_id: str, frame_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    prompts = payload.get("prompts")
    stage = payload.get("stage")
    if stage is not None and not isinstance(stage, str):
        raise ApiError(code="contract_invalid", message="阶段 / 幕号应为文本", status_code=400)
    expected = payload.get("hash")
    if not isinstance(prompts, dict) or not isinstance(expected, str) or not isinstance(payload.get("new_shot", False), bool):
        raise ApiError(code="contract_invalid", message="需要 prompts（对象）和 hash（文件 hash）", status_code=400)
    return _call(
        lambda: _service(request).save_frame(
            contract_id,
            frame_id,
            {str(key): str(value or "") for key, value in prompts.items()},
            expected_hash=expected,
            new_shot=payload.get("new_shot", False),
            stage=stage,
        )
    )


@router.put("/contracts/{contract_id}/fields")
def set_contract_fields(contract_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    fields = {key: str(value) for key, value in (payload.get("fields") or {}).items()}
    return _call(lambda: _service(request).set_fields(contract_id, fields, expected_hash=payload.get("hash")))


@router.get("/contracts/{contract_id}/results")
def contract_results(contract_id: str, request: Request) -> dict[str, Any]:
    return _call(lambda: _service(request).results(contract_id))


@router.get("/contracts/{contract_id}/frames/{frame_id}/image-prompts")
def image_prompts(contract_id: str, frame_id: str, request: Request, run: str = "", path: str = "",
                  prompt_hash: str = "", record_id: str = ""):
    service = _service(request)
    record = _call(lambda: service.prompt_record(contract_id, frame_id, run, path, prompt_hash, record_id))
    prompts = _call(lambda: service.record_prompts(contract_id, record))
    if prompts is not None:
        return {"source": "contract", "prompts": prompts}

    recovered = _call(lambda: recover_submission(
        request.app.state.job_manager, service.store.history, record.get("source_contract_id", contract_id),
        frame_id, record.get("prompt_hash"), record["run"], record["path"], target_id=contract_id,
    ))
    if recovered:
        return recovered
    raise ApiError(code="contract_prompts_unavailable", status_code=404,
                   message="这张图片没有可恢复的契约原文或完整提交词。")


@router.put("/contracts/{contract_id}/picks")
def update_contract_picks(contract_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    frame_id = str(payload.get("frame_id") or "").strip()
    if not frame_id:
        raise ApiError(code="contract_invalid", message="需要 frame_id", status_code=400)
    add = [str(item) for item in payload.get("add") or []]
    remove = [str(item) for item in payload.get("remove") or []]
    picks = _call(lambda: _service(request).update_picks(contract_id, frame_id, add=add, remove=remove))
    return {"id": contract_id, "picks": picks}
