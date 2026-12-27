from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

from tags_machine_core.web.errors import ApiError
from tags_machine_core.web.services.compare_v2 import COMPARE_BATCH_JOB, CompareV2Store

router = APIRouter()

AUTOSAVE_PATH = Path("output") / ".compare_workspace_autosave.json"


def _store(request: Request) -> CompareV2Store:
    return request.app.state.compare_v2_store


@router.get("/compare/workspace")
def get_compare_workspace() -> dict[str, Any]:
    if not AUTOSAVE_PATH.is_file():
        raise ApiError(
            code="workspace_not_found",
            message="No autosaved compare workspace found on server",
            status_code=404,
        )
    try:
        content = AUTOSAVE_PATH.read_text(encoding="utf-8")
        data = json.loads(content)
        if not isinstance(data, dict):
            raise ValueError("Autosave content is not a valid JSON object")
        return data
    except Exception as exc:
        raise ApiError(
            code="workspace_read_failed",
            message=f"Failed to read autosaved compare workspace: {exc}",
            status_code=500,
        ) from exc


@router.post("/compare/workspace")
async def save_compare_workspace(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception as exc:
        raise ApiError(
            code="invalid_json",
            message="Request body must be valid JSON",
            status_code=400,
        ) from exc

    if not isinstance(body, dict) or "rounds" not in body:
        raise ApiError(
            code="invalid_workspace",
            message="Workspace snapshot must contain 'rounds'",
            status_code=400,
        )

    try:
        AUTOSAVE_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Write to temporary file first then atomic rename
        temp_path = AUTOSAVE_PATH.with_suffix(".tmp")
        temp_path.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(AUTOSAVE_PATH)
        return {"status": "saved", "round_count": len(body.get("rounds", []))}
    except Exception as exc:
        raise ApiError(
            code="workspace_write_failed",
            message=f"Failed to write compare workspace autosave: {exc}",
            status_code=500,
        ) from exc


@router.delete("/compare/workspace")
def clear_compare_workspace() -> dict[str, Any]:
    if AUTOSAVE_PATH.is_file():
        try:
            AUTOSAVE_PATH.unlink()
        except OSError as exc:
            raise ApiError(
                code="workspace_delete_failed",
                message=f"Failed to delete autosaved compare workspace: {exc}",
                status_code=500,
            ) from exc
    return {"status": "cleared"}


# ---------------------------------------------------------------------------
# Compare Studio v2 API
# ---------------------------------------------------------------------------


@router.get("/compare/v2/index")
def get_compare_v2_index(request: Request) -> dict[str, Any]:
    return _store(request).get_index()


@router.get("/compare/v2/custom-history")
def list_custom_compare_history(request: Request):
    return request.app.state.history_compare_import.listing()


@router.post("/compare/v2/custom-history/{key}/preview")
def preview_custom_compare_history(key: str, request: Request):
    try:
        return request.app.state.history_compare_import.preview(key)
    except (OSError, ValueError) as exc:
        raise ApiError(code="history_preview_failed", message=str(exc), status_code=409) from exc


@router.post("/compare/v2/custom-history/commit")
def commit_custom_compare_history(payload: dict[str, Any], request: Request):
    try:
        return request.app.state.history_compare_import.commit(str(payload.get("token") or ""))
    except (OSError, ValueError) as exc:
        raise ApiError(code="history_commit_failed", message=str(exc), status_code=409) from exc


@router.post("/compare/v2/migrate-legacy")
def migrate_compare_legacy(request: Request) -> dict[str, Any]:
    try:
        return _store(request).migrate_legacy_autosave()
    except FileNotFoundError as exc:
        raise ApiError(code="legacy_not_found", message=str(exc), status_code=404) from exc
    except Exception as exc:
        raise ApiError(code="migration_failed", message=f"迁移旧存档失败: {exc}", status_code=500) from exc


@router.post("/compare/v2/artists")
def create_compare_artist(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return _store(request).create_artist(
            str(payload.get("name") or ""),
            node_ref=payload.get("nodeRef"),
            cover_path=payload.get("coverPath"),
        )
    except ValueError as exc:
        raise ApiError(code="invalid_artist", message=str(exc), status_code=400) from exc


@router.put("/compare/v2/artists/{artist_id}")
def update_compare_artist(artist_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return _store(request).update_artist(artist_id, payload)
    except KeyError as exc:
        raise ApiError(code="artist_not_found", message=f"Artist not found: {artist_id}", status_code=404) from exc


@router.delete("/compare/v2/artists/{artist_id}")
def delete_compare_artist(artist_id: str, request: Request) -> dict[str, Any]:
    try:
        _store(request).delete_artist(artist_id)
        return {"status": "deleted", "id": artist_id}
    except KeyError as exc:
        raise ApiError(code="artist_not_found", message=f"Artist not found: {artist_id}", status_code=404) from exc


@router.post("/compare/v2/experiments")
def create_compare_experiment(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    artist_id = str(payload.get("artistId") or "").strip()
    if not artist_id:
        raise ApiError(code="invalid_experiment", message="artistId is required", status_code=400)
    try:
        return _store(request).create_experiment(
            artist_id,
            str(payload.get("name") or "新对比实验"),
            description=str(payload.get("description") or ""),
            variants=payload.get("variants"),
            cases=payload.get("cases"),
            cells=payload.get("cells"),
        )
    except KeyError as exc:
        raise ApiError(code="artist_not_found", message=str(exc), status_code=404) from exc


@router.get("/compare/v2/experiments/{exp_id}")
def get_compare_experiment(
    exp_id: str, request: Request, offset: int = 0, limit: int | None = None, q: str = "",
) -> dict[str, Any]:
    try:
        if limit is not None and not 1 <= limit <= 100:
            raise ValueError("分页大小应在 1 到 100 之间")
        return _store(request).get_experiment(exp_id, offset=offset, limit=limit, query=q, stats=True)
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_experiment_id", message=str(exc), status_code=400) from exc


@router.get("/compare/v2/experiments/{exp_id}/positions/layout")
def get_compare_position_layout(exp_id: str, case_id: str, section: str, request: Request):
    try:
        return _store(request).position_layout(exp_id, case_id, section)
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_position", message=str(exc), status_code=400) from exc


@router.post("/compare/v2/experiments/{exp_id}/positions/preview")
def preview_compare_positions(exp_id: str, payload: dict[str, Any], request: Request):
    try:
        return _store(request).preview_positions(exp_id, payload.get("variant"), payload.get("caseId"))
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_position", message=str(exc), status_code=400) from exc


@router.put("/compare/v2/experiments/{exp_id}")
def save_compare_experiment(exp_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return _store(request).save_experiment(exp_id, payload)
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_experiment", message=str(exc), status_code=400) from exc


@router.put("/compare/v2/experiments/{exp_id}/review")
def set_compare_experiment_review(exp_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    reviewed = payload.get("reviewed")
    if not isinstance(reviewed, bool):
        raise ApiError(code="invalid_review", message="reviewed must be a boolean", status_code=400)
    try:
        _store(request).set_experiment_reviewed(exp_id, reviewed)
    except KeyError as exc:
        raise ApiError(code="experiment_not_found", message=f"Experiment not found: {exp_id}", status_code=404) from exc
    return {"id": exp_id, "reviewed": reviewed}


@router.delete("/compare/v2/experiments/{exp_id}")
def delete_compare_experiment(exp_id: str, request: Request) -> dict[str, Any]:
    try:
        _store(request).delete_experiment(exp_id)
        return {"status": "deleted", "id": exp_id}
    except KeyError as exc:
        raise ApiError(code="experiment_not_found", message=f"Experiment not found: {exp_id}", status_code=404) from exc


@router.patch("/compare/v2/experiments/{exp_id}/cells/{case_id}/{variant_id}")
def patch_compare_cell(
    exp_id: str,
    case_id: str,
    variant_id: str,
    payload: dict[str, Any],
    request: Request,
) -> dict[str, Any]:
    try:
        return _store(request).patch_cell(exp_id, case_id, variant_id, payload)
    except KeyError as exc:
        raise ApiError(code="cell_not_found", message=str(exc), status_code=404) from exc
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc


@router.get("/compare/v2/artists/{artist_id}/diff-groups")
def get_compare_artist_diff_groups(
    artist_id: str,
    request: Request,
    experiment_id: str | None = None,
    group_by: str = "actual_diff",
    offset: int = 0, limit: int | None = None, group_key: str | None = None,
    item_offset: int = 0, item_limit: int = 24, kind: str = "all", sort: str = "default",
) -> dict[str, Any]:
    try:
        paging = None if limit is None else dict(
            offset=max(0, offset), limit=min(40, max(1, limit)), group_key=group_key,
            item_offset=max(0, item_offset), item_limit=min(100, max(1, item_limit)), kind=kind, sort=sort,
        )
        return _store(request).get_artist_diff_groups(
            artist_id,
            paging=paging,
            experiment_id=experiment_id or None,
            group_by=group_by,
        )
    except KeyError as exc:
        raise ApiError(code="artist_not_found", message=str(exc), status_code=404) from exc


@router.post("/compare/v2/import-folder/scan")
def scan_compare_import_folder(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    folder_path = str(payload.get("path") or "").strip()
    if not folder_path:
        raise ApiError(code="missing_folder_path", message="path is required", status_code=400)
    limit = int(payload.get("limit") if payload.get("limit") is not None else 100)
    offset = int(payload.get("offset") or 0)
    try:
        return _store(request).scan_external_folder(folder_path, limit=limit, offset=offset)
    except FileNotFoundError as exc:
        raise ApiError(code="folder_not_found", message=str(exc), status_code=404) from exc


@router.post("/compare/v2/import-folder/commit")
def commit_compare_import_folder(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    folder_path = str(payload.get("path") or "").strip()
    if not folder_path:
        raise ApiError(code="missing_folder_path", message="path is required", status_code=400)
    limit = int(payload.get("limit") if payload.get("limit") is not None else 200)
    offset = int(payload.get("offset") or 0)
    try:
        return _store(request).import_external_folder(
            folder_path,
            artist_mode=str(payload.get("artistMode") or "auto_split"),
            artist_name=payload.get("artistName"),
            experiment_name=payload.get("experimentName"),
            limit=limit,
            offset=offset,
            include_artists=payload.get("includeArtists"),
            target_experiment_id=payload.get("targetExperimentId") or None,
            result_index=request.app.state.result_index,
        )
    except FileNotFoundError as exc:
        raise ApiError(code="folder_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_experiment_id", message=str(exc), status_code=400) from exc


@router.post("/compare/v2/experiments/{exp_id}/run")
def run_compare_experiment(exp_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return _store(request).start_experiment_run(
            exp_id,
            manager=request.app.state.job_manager,
            api=request.app.state.generation_api,
            output_root=request.app.state.config.runtime.output_dir,
            case_ids=payload.get("caseIds"),
            variant_ids=payload.get("variantIds"),
            cell_keys=payload.get("cellKeys"),
            skip_completed=bool(payload.get("skipCompleted", True)),
            only_failed=bool(payload.get("onlyFailed", False)),
            frame_interval=float(payload.get("frameInterval") or 0.0),
            frame_interval_jitter=float(payload.get("frameIntervalJitter") or 0.0),
        )
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="compare_run_invalid", message=str(exc), status_code=400) from exc


@router.get("/compare/v2/experiments/{exp_id}/summary")
def get_compare_experiment_summary(exp_id: str, request: Request) -> dict[str, Any]:
    try:
        return _store(request).get_experiment_summary(
            exp_id,
            job_manager=request.app.state.job_manager,
        )
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_experiment_id", message=str(exc), status_code=400) from exc


@router.get("/compare/v2/experiments/{exp_id}/cases")
def list_compare_experiment_cases(
    exp_id: str,
    request: Request,
    offset: int = 0,
    limit: int = 20,
    compact: bool = True,
) -> dict[str, Any]:
    try:
        return _store(request).list_experiment_cases(
            exp_id,
            offset=offset,
            limit=limit,
            compact=compact,
        )
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_experiment_id", message=str(exc), status_code=400) from exc


@router.get("/compare/v2/experiments/{exp_id}/feedback")
def get_compare_experiment_feedback(
    exp_id: str,
    request: Request,
    ratings: str | None = None,
    include_notes: bool = True,
) -> dict[str, Any]:
    rating_list = [r.strip() for r in ratings.split(",") if r.strip()] if ratings else None
    try:
        return _store(request).get_experiment_feedback(
            exp_id,
            ratings=rating_list,
            include_unrated_with_notes=include_notes,
        )
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_experiment_id", message=str(exc), status_code=400) from exc


@router.patch("/compare/v2/experiments/{exp_id}/brief")
def patch_compare_experiment_brief(exp_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return _store(request).update_experiment_brief(exp_id, payload)
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_experiment_id", message=str(exc), status_code=400) from exc


@router.post("/compare/v2/experiments/{exp_id}/cases/import")
def import_compare_experiment_cases(exp_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    source = str(payload.get("source") or "").strip()
    if not source:
        raise ApiError(code="missing_source", message="source is required (paths|folder|history|experiment)", status_code=400)
    options = {k: v for k, v in payload.items() if k != "source"}
    try:
        return _store(request).import_cases(
            exp_id,
            source=source,
            options=options,
            result_index=request.app.state.result_index,
            output_history=request.app.state.output_history,
        )
    except FileNotFoundError as exc:
        raise ApiError(code="source_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_case_import", message=str(exc), status_code=400) from exc


@router.post("/compare/v2/experiments/{exp_id}/variants/build")
def build_compare_experiment_variants(exp_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    builders = payload.get("builders")
    if builders is None and isinstance(payload.get("variants"), list):
        builders = payload.get("variants")
    if not isinstance(builders, list) or not builders:
        raise ApiError(code="invalid_builders", message="builders must be a non-empty list", status_code=400)
    try:
        return _store(request).build_variants(
            exp_id,
            builders=builders,
            replace_non_baseline=bool(payload.get("replaceNonBaseline", False)),
            dedupe=bool(payload.get("dedupe", True)),
        )
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_builders", message=str(exc), status_code=400) from exc


@router.post("/compare/v2/experiments/{exp_id}/preview-run")
def preview_compare_experiment_run(exp_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return _store(request).preview_experiment_run(
            exp_id,
            case_ids=payload.get("caseIds"),
            variant_ids=payload.get("variantIds"),
            cell_keys=payload.get("cellKeys"),
            skip_completed=bool(payload.get("skipCompleted", True)),
            only_failed=bool(payload.get("onlyFailed", False)),
            sample_limit=int(payload.get("sampleLimit") if payload.get("sampleLimit") is not None else 6),
            full_samples=bool(payload.get("fullSamples", False)),
        )
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_preview", message=str(exc), status_code=400) from exc


@router.post("/compare/v2/experiments/{exp_id}/compute-similarity")
def compute_compare_experiment_similarity(
    exp_id: str,
    request: Request,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body = payload or {}
    try:
        return _store(request).compute_experiment_similarity(
            exp_id,
            force=bool(body.get("force", False)),
        )
    except FileNotFoundError as exc:
        raise ApiError(code="experiment_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_experiment_id", message=str(exc), status_code=400) from exc


@router.post("/compare/v2/plan/apply")
def apply_compare_plan(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return _store(request).apply_plan(
            payload,
            result_index=request.app.state.result_index,
            output_history=request.app.state.output_history,
        )
    except FileNotFoundError as exc:
        raise ApiError(code="plan_resource_not_found", message=str(exc), status_code=404) from exc
    except KeyError as exc:
        raise ApiError(code="artist_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_plan", message=str(exc), status_code=400) from exc


@router.post("/compare/v2/inspect-path")
def inspect_compare_local_path(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    target_path = str(payload.get("path") or "").strip()
    if not target_path:
        raise ApiError(code="missing_path", message="path is required", status_code=400)
    try:
        return _store(request).inspect_local_image(
            target_path,
            result_index=request.app.state.result_index,
        )
    except FileNotFoundError as exc:
        raise ApiError(code="image_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_image", message=str(exc), status_code=400) from exc


@router.post("/compare/v2/jobs/{job_id}/cancel")
def cancel_compare_job(job_id: str, request: Request) -> dict[str, Any]:
    try:
        job = request.app.state.job_manager.cancel(job_id)
        return job.to_dict()
    except KeyError as exc:
        raise ApiError(code="job_not_found", message=f"Job not found: {job_id}", status_code=404) from exc


@router.post("/compare/v2/jobs/{job_id}/resume")
def resume_compare_job(job_id: str, request: Request) -> dict[str, Any]:
    try:
        return _store(request).resume_experiment_run(
            job_id,
            manager=request.app.state.job_manager,
            api=request.app.state.generation_api,
        )
    except KeyError as exc:
        raise ApiError(code="job_not_found", message=f"Job not found: {job_id}", status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="job_not_resumable", message=str(exc), status_code=409) from exc
