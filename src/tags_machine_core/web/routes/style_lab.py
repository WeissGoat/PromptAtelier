from __future__ import annotations

import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError

from tags_machine_core.json_tools import sanitize_json_for_display
from tags_machine_core.llm import LLMError, translate_tags
from tags_machine_core.llm.google_translate import google_translate_tags
from tags_machine_core.style_lab import RegenSettings, StyleLabService, WorkspaceInfo, WorkspaceStore
from tags_machine_core.style_lab.artist_test import ArtistTestSettings
from tags_machine_core.style_lab.probe import ProbeSettings
from tags_machine_core.style_lab.custom_groups import GroupRef
from tags_machine_core.style_lab.preparation import PreparationService
from tags_machine_core.style_lab.test_plans import TestPlanService
from tags_machine_core.style_lab.custom_groups import digest
from tags_machine_core.style_lab.export import ExportConflictError, ExportError, ExportRequest
from tags_machine_core.style_lab.material_tests import library_groups
from tags_machine_core.style_lab.library import LibraryIndex, parse_facet_params
from tags_machine_core.style_lab.recipe import Recipe, RecipeConflictError
from tags_machine_core.style_lab.service import DuplicateRequestError
from tags_machine_core.style_lab.shelf import SHELF_SCHEMA, MaterialShelf, ShelfStore
from tags_machine_core.style_lab.tokens import tokenize
from tags_machine_core.style_lab.metadata import IMAGE_SUFFIXES, read_source_parameters
from tags_machine_core.web.errors import ApiError
from tags_machine_core.web.services.node_library import node_library_index


router = APIRouter(prefix="/style-lab")

MAX_TRANSLATE_TEXTS = 2000


def _store(request: Request) -> WorkspaceStore:
    return request.app.state.style_lab_store


def _service(request: Request) -> StyleLabService:
    return request.app.state.style_lab_service


def _workspace(request: Request, workspace_id: str) -> WorkspaceInfo:
    try:
        return _store(request).get(workspace_id)
    except KeyError as exc:
        raise ApiError(code="workspace_not_found", message=f"Workspace not found: {workspace_id}", status_code=404) from exc


def _analyze(request: Request, info: WorkspaceInfo) -> str | None:
    # 翻译和分类只是增强，起不来不影响打开工作区。
    try:
        return _service(request).start_analysis(info)
    except Exception:  # noqa: BLE001
        return None


# Fields used by the grid, filters, and full-screen viewer. Prompt search loads its own index.
_CARD_FIELDS = {"id", "path", "rel_path", "post", "model", "flags", "vibe", "seed", "steps", "scale", "sampler", "has_metadata"}
_COMPACT_THRESHOLD = 100
_JS_MAX_SAFE_INTEGER = 2**53 - 1


def _web_seed(seed: int) -> int | str:
    # JSON.parse rounds integers larger than Number.MAX_SAFE_INTEGER.
    return str(seed) if seed > _JS_MAX_SAFE_INTEGER else seed


def _web_seed_fields(data: dict[str, Any]) -> dict[str, Any]:
    for key in ("seed", "extra_noise_seed"):
        value = data.get(key)
        if isinstance(value, int) and value > _JS_MAX_SAFE_INTEGER:
            data = {**data, key: str(value)}
    return data


def _web_run(run: dict[str, Any]) -> dict[str, Any]:
    return {
        **run,
        "settings": _web_seed_fields(run.get("settings") or {}),
        "items": [_web_seed_fields(item) for item in run["items"]],
    }


def _workspace_payload(store: WorkspaceStore, info: WorkspaceInfo, compact: bool = False) -> dict[str, Any]:
    index = store.load_index(info)
    cards = compact and len(index.images) > _COMPACT_THRESHOLD
    return {
        "schema": "tags-machine-core.web.style-lab-workspace/v1",
        "image_view": "cards" if cards else "full",
        "workspace": info.model_dump(mode="json", by_alias=True),
        "scanned_at": index.scanned_at,
        "images": [
            _web_seed_fields(record.model_dump(mode="json", include=_CARD_FIELDS if cards else None))
            for record in index.images
        ],
    }


@router.get("/workspaces")
def list_workspaces(request: Request) -> dict[str, Any]:
    return {
        "schema": "tags-machine-core.web.style-lab-workspaces/v1",
        "workspaces": [item.model_dump(mode="json", by_alias=True) for item in _store(request).list_workspaces()],
    }


@router.post("/workspaces")
def open_workspace(data: dict[str, Any], request: Request, compact: bool = False) -> dict[str, Any]:
    store = _store(request)
    root = str(data.get("root") or "").strip().strip('"')
    files = data.get("files")
    name = str(data.get("name") or "").strip() or None
    try:
        if root:
            info = store.open_folder(root, name=name)
        elif isinstance(files, list):
            info = store.open_files([str(item).strip().strip('"') for item in files], name=name)
        else:
            raise ApiError(code="invalid_workspace", message="Provide root or files", status_code=400)
    except FileNotFoundError as exc:
        raise ApiError(code="workspace_source_not_found", message=str(exc), status_code=404) from exc
    index = store.load_index(info)
    stats = None
    if index.scanned_at is None or data.get("rescan") or store.needs_rescan(info):
        _, stats = store.scan(info)
    return {**_workspace_payload(store, info, compact), "scan": stats, "analysis_job_id": _analyze(request, info)}


@router.get("/workspaces/{workspace_id}")
def get_workspace(workspace_id: str, request: Request, compact: bool = False) -> dict[str, Any]:
    store = _store(request)
    info = _workspace(request, workspace_id)
    if store.needs_rescan(info):
        store.scan(info)
    return _workspace_payload(store, info, compact)


@router.get("/workspaces/{workspace_id}/prompts")
def workspace_prompts(workspace_id: str, request: Request) -> dict[str, str]:
    records = _store(request).load_index(_workspace(request, workspace_id)).images
    return {record.id: record.prompt for record in records}


@router.put("/workspaces/{workspace_id}/name")
def rename_workspace(workspace_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    name = " ".join(str(data.get("name") or "").split())
    if not name:
        raise ApiError(code="invalid_workspace_name", message="Name must not be empty", status_code=400)
    if len(name) > 80:
        raise ApiError(code="invalid_workspace_name", message="Name is too long (max 80)", status_code=400)
    info = _store(request).rename(_workspace(request, workspace_id), name)
    return {"workspace": info.model_dump(mode="json", by_alias=True)}


@router.delete("/workspaces/{workspace_id}")
def delete_workspace(workspace_id: str, request: Request) -> dict[str, Any]:
    """从列表删掉工作区：图片组的数据移到 runtime 的 trash/，文件夹工作区只从列表去掉（.stylelab 保留）。"""
    store = _store(request)
    info = _workspace(request, workspace_id)
    if store.has_active_runs(info):
        raise ApiError(code="workspace_busy", message="这个工作区还有没跑完的出图，先停止或等它跑完", status_code=409)
    trash = store.remove(info)
    return {"removed": info.id, "kind": info.kind, "trash": str(trash) if trash else None}


@router.post("/workspaces/{workspace_id}/scan")
def scan_workspace(workspace_id: str, request: Request, compact: bool = False) -> dict[str, Any]:
    store = _store(request)
    info = _workspace(request, workspace_id)
    _, stats = store.scan(info)
    return {**_workspace_payload(store, info, compact), "scan": stats, "analysis_job_id": _analyze(request, info)}


@router.post("/workspaces/{workspace_id}/analyze")
def analyze(workspace_id: str, request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    return {"job_id": _service(request).start_analysis(info)}


@router.get("/workspaces/{workspace_id}/analysis")
def get_analysis(workspace_id: str, request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    return {"schema": "tags-machine-core.web.style-lab-analysis/v1", **_service(request).analysis(info)}


@router.post("/workspaces/{workspace_id}/upload")
async def upload_images(workspace_id: str, request: Request, compact: bool = False) -> dict[str, Any]:
    store = _store(request)
    info = _workspace(request, workspace_id)
    if info.kind != "files":
        raise ApiError(code="upload_not_supported", message="Only image-group workspaces accept uploads", status_code=400)
    form = await request.form()
    uploads = store.uploads_dir(info)
    uploads.mkdir(parents=True, exist_ok=True)
    saved = 0
    for item in form.getlist("files"):
        filename = getattr(item, "filename", None)
        if not filename or not hasattr(item, "read"):
            continue
        clean = re.sub(r'[\\/*?:"<>|]', "_", Path(filename).name)
        if Path(clean).suffix.lower() not in IMAGE_SUFFIXES:
            continue
        target = uploads / clean
        if target.exists():
            target = uploads / f"{target.stem}_{int(time.time() * 1000)}{target.suffix}"
        target.write_bytes(await item.read())
        saved += 1
    if saved == 0:
        raise ApiError(code="no_images_uploaded", message="No PNG/WebP/JPEG files in upload", status_code=400)
    _, stats = store.scan(info)
    return {
        **_workspace_payload(store, info, compact),
        "scan": stats,
        "uploaded": saved,
        "analysis_job_id": _analyze(request, info),
    }


@router.post("/workspaces/{workspace_id}/images/remove")
def remove_images(workspace_id: str, data: dict[str, Any], request: Request, compact: bool = False) -> dict[str, Any]:
    store = _store(request)
    info = _workspace(request, workspace_id)
    image_ids = data.get("image_ids")
    if not isinstance(image_ids, list) or not image_ids:
        raise ApiError(code="invalid_image_ids", message="Provide image_ids", status_code=400)
    info, removed = store.remove_images(info, [str(item) for item in image_ids])
    _, stats = store.scan(info)
    return {**_workspace_payload(store, info, compact), "scan": stats, "removed": removed}


@router.post("/workspaces/{workspace_id}/images/restore")
def restore_images(workspace_id: str, request: Request, compact: bool = False) -> dict[str, Any]:
    store = _store(request)
    info = store.restore_images(_workspace(request, workspace_id))
    _, stats = store.scan(info)
    return {**_workspace_payload(store, info, compact), "scan": stats, "analysis_job_id": _analyze(request, info)}


@router.get("/workspaces/{workspace_id}/images/{image_id}")
def get_image_detail(workspace_id: str, image_id: str, request: Request, raw: bool = True) -> dict[str, Any]:
    store = _store(request)
    info = _workspace(request, workspace_id)
    try:
        record = store.find_image(info, image_id)
    except KeyError as exc:
        raise ApiError(code="image_not_found", message=f"Image not found: {image_id}", status_code=404) from exc
    image = _web_seed_fields(record.model_dump(mode="json"))
    if not raw:
        return {"image": image}
    params, png_text = read_source_parameters(Path(record.path))
    return {
        "schema": "tags-machine-core.web.style-lab-image/v1",
        "image": image,
        "raw_parameters": _web_seed_fields(sanitize_json_for_display(params)),
        "png_text_keys": sorted(png_text),
    }


def _workspace_file(request: Request, workspace_id: str, image_id: str | None, path: str | None) -> Path:
    """工作区里的原图（按 image_id）或出图结果（按 path）；不在工作区里的路径一律拒绝。"""
    store = _store(request)
    info = _workspace(request, workspace_id)
    if image_id:
        try:
            target = Path(store.find_image(info, image_id).path)
        except KeyError as exc:
            raise ApiError(code="image_not_found", message=f"Image not found: {image_id}", status_code=404) from exc
    elif path:
        target = Path(path)
        if not store.is_allowed_file(info, target):
            raise ApiError(code="file_not_in_workspace", message=f"File is not part of this workspace: {path}", status_code=403)
    else:
        raise ApiError(code="missing_file", message="Provide image_id or path", status_code=400)
    if not target.is_file():
        raise ApiError(code="file_not_found", message=f"File not found: {target}", status_code=404)
    return target


def _reveal_in_explorer(target: Path) -> None:
    # 文件名里常有逗号（提示词当文件名），"explorer /select," 加了引号也会在逗号处截断，
    # 所以直接调 Shell 接口；已经开着的同一文件夹窗口会被复用。
    import ctypes

    shell32 = ctypes.windll.shell32
    ole32 = ctypes.windll.ole32
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long

    initialized = ole32.CoInitialize(None) in (0, 1)  # S_OK / S_FALSE 都要配对 CoUninitialize
    try:
        pidl = shell32.ILCreateFromPathW(str(target))
        if not pidl:
            raise OSError(f"Cannot resolve shell item: {target}")
        try:
            result = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
        finally:
            shell32.ILFree(pidl)
        if result != 0:
            raise OSError(f"SHOpenFolderAndSelectItems failed: {result & 0xFFFFFFFF:#010x}")
    finally:
        if initialized:
            ole32.CoUninitialize()


@router.get("/workspaces/{workspace_id}/file-info")
def workspace_file_info(
    workspace_id: str,
    request: Request,
    image_id: str | None = None,
    path: str | None = None,
) -> dict[str, Any]:
    target = _workspace_file(request, workspace_id, image_id, path).resolve()
    stat = target.stat()
    return {
        "schema": "tags-machine-core.web.style-lab-file-info/v1",
        "path": str(target),
        "size_bytes": stat.st_size,
        "modified_at": stat.st_mtime,
    }


@router.post("/workspaces/{workspace_id}/reveal")
def reveal_workspace_file(workspace_id: str, data: dict, request: Request) -> dict[str, Any]:
    target = _workspace_file(request, workspace_id, data.get("image_id"), data.get("path")).resolve()
    if sys.platform != "win32":
        raise ApiError(
            code="desktop_integration_unsupported",
            message="Opening a file location is currently supported on Windows only",
            status_code=501,
        )
    try:
        _reveal_in_explorer(target)
    except OSError as exc:
        raise ApiError(code="reveal_failed", message=str(exc), status_code=500) from exc
    return {"schema": "tags-machine-core.web.style-lab-reveal/v1", "opened": True, "path": str(target)}


@router.get("/workspaces/{workspace_id}/file")
def read_workspace_file(
    workspace_id: str,
    request: Request,
    image_id: str | None = None,
    path: str | None = None,
    size: int = 0,
) -> FileResponse:
    target = _workspace_file(request, workspace_id, image_id, path)
    if size > 0:
        try:
            thumb = request.app.state.result_index.thumbnail_for(target, size)
        except OSError as exc:
            raise ApiError(code="thumbnail_failed", message=str(exc), status_code=400) from exc
        media_type = "image/webp" if thumb.suffix.lower() == ".webp" else None
        return FileResponse(thumb, media_type=media_type, headers={"Cache-Control": "private, max-age=86400"})
    return FileResponse(target)


@router.post("/workspaces/{workspace_id}/regenerate")
def regenerate(workspace_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    image_id = str(data.get("image_id") or "")
    try:
        settings = RegenSettings.model_validate(data.get("settings") or {})
    except ValidationError as exc:
        raise ApiError(code="invalid_regen_settings", message=str(exc), status_code=400) from exc
    try:
        run = _service(request).start_regenerate(info, image_id, settings, force=bool(data.get("force")))
    except DuplicateRequestError as exc:
        raise _duplicate_error(exc) from exc
    except KeyError as exc:
        raise ApiError(code="image_not_found", message=f"Image not found: {image_id}", status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="regenerate_failed", message=str(exc), status_code=400) from exc
    return {"schema": "tags-machine-core.web.style-lab-run/v1", "run": _web_run(run)}


@router.get("/workspaces/{workspace_id}/runs")
def list_runs(
    workspace_id: str, request: Request, image_id: str | None = None, recipe_id: str | None = None
) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    service = _service(request)
    runs = [
        _web_run(service.reconcile_run(info, run))
        for run in _store(request).list_runs(info, image_id=image_id, recipe_id=recipe_id)
    ]
    return {"schema": "tags-machine-core.web.style-lab-runs/v1", "runs": runs}


@router.get("/workspaces/{workspace_id}/runs/{run_id}")
def get_run(workspace_id: str, run_id: str, request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    try:
        run = _store(request).get_run(info, run_id)
    except KeyError as exc:
        raise ApiError(code="run_not_found", message=f"Run not found: {run_id}", status_code=404) from exc
    return {"schema": "tags-machine-core.web.style-lab-run/v1", "run": _web_run(_service(request).reconcile_run(info, run))}


def _recipe_summary(recipe: Recipe) -> dict[str, Any]:
    return {
        "id": recipe.id,
        "name": recipe.name,
        "version": recipe.version,
        "stage": recipe.stage,
        "locked": recipe.locked,
        "source_image_id": recipe.source_image_id,
        "group_id": recipe.group_id,
        "source_group": recipe.source_group.model_dump() if recipe.source_group else None,
        "preparation": recipe.preparation,
        "updated_at": recipe.updated_at,
    }


def _get_recipe(request: Request, info: WorkspaceInfo, recipe_id: str) -> Recipe:
    try:
        return _service(request).recipes(info).get(recipe_id)
    except KeyError as exc:
        raise ApiError(code="recipe_not_found", message=f"Recipe not found: {recipe_id}", status_code=404) from exc


def _parse_recipe(data: Any) -> Recipe:
    try:
        return Recipe.model_validate(data)
    except ValidationError as exc:
        raise ApiError(code="invalid_recipe", message=str(exc), status_code=400) from exc


@router.get("/workspaces/{workspace_id}/recipes")
def list_recipes(workspace_id: str, request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    service = _service(request)
    preparation = PreparationService(service, info)
    plans = TestPlanService(service, info).list()
    summaries = []
    for recipe in service.recipes(info).list():
        state = preparation.status(recipe)
        plan = next((value for value in plans if recipe.id in value["recipe_ids"] and value["status"] not in {"draft", "awaiting_content"}), None)
        test_summary = None
        if plan:
            current = state["status"] == "ready" and plan["recipes"][recipe.id]["hash"] == digest(recipe.model_dump(mode="json", by_alias=True))
            related = {item["id"]: item for item in plan["items"] if item["recipe_id"] == recipe.id}
            by_id = {item["id"]: item for item in plan["items"]}
            for item in list(related.values()):
                dependency = item.get("dependency")
                while dependency and dependency not in related:
                    related[dependency] = by_id[dependency]
                    dependency = by_id[dependency].get("dependency")
            statuses = {item["status"] for item in related.values()}
            status = plan["status"]
            if statuses == {"succeeded"} and not any(item.get("blocks_following") for item in related.values()):
                status = "succeeded"
            elif status not in {"queued", "running"}:
                status = "partial" if "succeeded" in statuses else "failed"
            roles = {}
            for item in related.values():
                roles.setdefault(item.get("role", item["kind"]), []).append(item["status"])
            test_summary = {"plan_id": plan["id"], "status": status if current else "stale", "roles": roles}
        summaries.append({**_recipe_summary(recipe), "preparation": state, "test_summary": test_summary})
    return {"recipes": summaries}


@router.post("/workspaces/{workspace_id}/recipes")
def create_recipe(workspace_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    """从图片新建配方（draft=true 时只返回不保存）；或者给 recipe，保存前端先生成、改过的草稿。"""
    info = _workspace(request, workspace_id)
    if data.get("recipe") is not None:
        now = time.time()
        draft = _parse_recipe(data["recipe"]).model_copy(update={"version": 1, "created_at": now, "updated_at": now})
        try:
            if draft.source_group or draft.preparation:
                PreparationService(_service(request), info).validate_recipe(draft)
            created = _service(request).recipes(info).create(draft)
        except RecipeConflictError as exc:
            raise ApiError(code="recipe_conflict", message=str(exc), status_code=409) from exc
        except ValueError as exc:
            raise ApiError(code="invalid_recipe", message=str(exc), status_code=400) from exc
        return {"recipe": created.model_dump(mode="json", by_alias=True)}
    try:
        recipe = _service(request).create_recipe(
            info,
            str(data.get("image_id") or ""),
            name=str(data.get("name") or "").strip() or None,
            group_id=str(data.get("group_id") or "").strip() or None,
            source_group=GroupRef.model_validate(data["source_group"]) if data.get("source_group") else None,
            draft=bool(data.get("draft")),
        )
    except KeyError as exc:
        raise ApiError(code="image_not_found", message=f"Image not found: {data.get('image_id')}", status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="recipe_create_failed", message=str(exc), status_code=400) from exc
    return {"recipe": recipe.model_dump(mode="json", by_alias=True)}


@router.post("/workspaces/{workspace_id}/recipes/preview")
def preview_recipe(workspace_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    """预览未保存的草稿：返回实际会发给 NovelAI 的提示词、负面和角色提示词。"""
    info = _workspace(request, workspace_id)
    recipe = _parse_recipe(data.get("recipe"))
    try:
        return {"preview": _service(request).preview_recipe(info, recipe)}
    except (ValueError, ValidationError, FileNotFoundError) as exc:
        raise ApiError(code="recipe_preview_failed", message=str(exc), status_code=400) from exc


@router.get("/workspaces/{workspace_id}/recipes/{recipe_id}")
def get_recipe(workspace_id: str, recipe_id: str, request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    recipe = _get_recipe(request, info, recipe_id)
    return {
        "recipe": recipe.model_dump(mode="json", by_alias=True),
        "history": _service(request).recipes(info).history(recipe_id),
    }


@router.put("/workspaces/{workspace_id}/recipes/{recipe_id}")
def save_recipe(workspace_id: str, recipe_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    _get_recipe(request, info, recipe_id)
    recipe = _parse_recipe(data.get("recipe"))
    if recipe.id != recipe_id:
        raise ApiError(code="invalid_recipe", message="Recipe id does not match the URL", status_code=400)
    try:
        with _store(request).lock:
            saved = _service(request).recipes(info).save(recipe, base_version=int(data.get("base_version") or 0))
    except RecipeConflictError as exc:
        raise ApiError(code="recipe_conflict", message=str(exc), status_code=409) from exc
    return {"recipe": saved.model_dump(mode="json", by_alias=True)}


@router.delete("/workspaces/{workspace_id}/recipes/{recipe_id}")
def delete_recipe(workspace_id: str, recipe_id: str, request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    try:
        _service(request).recipes(info).delete(recipe_id)
    except KeyError as exc:
        raise ApiError(code="recipe_not_found", message=f"Recipe not found: {recipe_id}", status_code=404) from exc
    return {"deleted": recipe_id}


@router.get("/workspaces/{workspace_id}/recipes/{recipe_id}/versions/{version}")
def get_recipe_version(workspace_id: str, recipe_id: str, version: int, request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    try:
        recipe = _service(request).recipes(info).get_version(recipe_id, version)
    except KeyError as exc:
        raise ApiError(code="recipe_not_found", message=str(exc), status_code=404) from exc
    return {"recipe": recipe.model_dump(mode="json", by_alias=True)}


@router.post("/workspaces/{workspace_id}/recipes/{recipe_id}/generate")
def generate_recipe(workspace_id: str, recipe_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    _get_recipe(request, info, recipe_id)
    try:
        settings = RegenSettings.model_validate(data.get("settings") or {})
        run = _service(request).start_recipe_run(info, recipe_id, settings, force=bool(data.get("force")))
    except DuplicateRequestError as exc:
        raise _duplicate_error(exc) from exc
    except ValidationError as exc:
        raise ApiError(code="invalid_regen_settings", message=str(exc), status_code=400) from exc
    except ValueError as exc:
        raise ApiError(code="recipe_generate_failed", message=str(exc), status_code=400) from exc
    return {"schema": "tags-machine-core.web.style-lab-run/v1", "run": _web_run(run)}


@router.get("/library/groups")
def material_groups(role: str, request: Request):
    if role not in {"character", "action"}:
        raise ApiError(code="invalid_role", message="role must be character or action", status_code=400)
    groups = library_groups(_library(request), role)
    return {"groups": [{"id": key, "count": len(groups[key])} for key in sorted(groups)]}


@router.get("/library/search")
def library_search(
    role: str,
    request: Request,
    q: str = "",
    facet: list[str] = Query(default=[]),
    offset: int = 0,
    limit: int = 30,
    refresh: bool = False,
) -> dict[str, Any]:
    """素材搜索：内容相同的副本目录合并成一条；动作附带 classify.yaml 分面和各分面的计数。"""
    if role not in {"character", "action"}:
        raise ApiError(code="invalid_role", message="role must be character or action", status_code=400)
    result = _library(request).search(
        role,
        q,
        parse_facet_params(facet),
        offset=max(0, offset),
        limit=max(1, min(limit, 100)),
        refresh=refresh,
    )
    return {"schema": "tags-machine-core.web.style-lab-library/v1", "role": role, **result}


def _library(request: Request) -> LibraryIndex:
    state = request.app.state
    index = getattr(state, "node_library_index", None)
    created = index is None
    index = node_library_index(request)
    if created:
        # 动作库第一次建索引要十几秒：打开配方页先搜角色时，后台把动作也建好。
        threading.Thread(target=index.entries, args=("action",), daemon=True, name="style-lab-library-warm").start()
    return index


def _shelf(request: Request) -> ShelfStore:
    state = request.app.state
    store = getattr(state, "style_lab_shelf", None)
    if store is None:
        store = ShelfStore(_service(request).store.runtime_dir / "material_shelf.json")
        state.style_lab_shelf = store
    return store


@router.get("/shelf")
def get_shelf(request: Request) -> dict[str, Any]:
    return {"schema": SHELF_SCHEMA, **_shelf(request).load().model_dump(mode="json")}


@router.put("/shelf")
def put_shelf(data: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        shelf = MaterialShelf.model_validate(data)
    except ValidationError as exc:
        raise ApiError(code="invalid_shelf", message=str(exc), status_code=400) from exc
    return {"schema": SHELF_SCHEMA, **_shelf(request).save(shelf).model_dump(mode="json")}


@router.get("/library/node")
def library_node(ref: str, role: str, request: Request) -> dict[str, Any]:
    """素材卡片：节点的 tag 按部位分组，下划线换成空格，可直接放进提示词。"""
    if role not in {"character", "action"}:
        raise ApiError(code="invalid_role", message="role must be character or action", status_code=400)
    try:
        node = request.app.state.node_workspace.read_runtime_node(ref, role=role)
    except (FileNotFoundError, ValueError) as exc:
        raise ApiError(code="node_not_found", message=str(exc), status_code=404) from exc
    sections = []
    for name, tags in (node.tags or {}).items():
        cleaned = [_clean_library_tag(tag) for tag in tags if str(tag).strip()]
        if cleaned:
            sections.append({"name": name, "tags": list(dict.fromkeys(cleaned))})
    if not sections:
        texts = [fragment.text for fragment in node.prompt.positive if fragment.text.strip()]
        tokens = [token.text for text in texts for token in tokenize(text).tokens]
        if tokens:
            sections.append({"name": "prompt", "tags": list(dict.fromkeys(tokens))})
    return {
        "ref": ref,
        "role": role,
        "name": node.name or Path(ref).name,
        "sections": sections,
        "has_preview": request.app.state.node_workspace.preview_image(ref) is not None,
    }


def _clean_library_tag(tag: str) -> str:
    return " ".join(str(tag).replace("_", " ").split())


@router.get("/llm/status")
def llm_status(request: Request) -> dict[str, Any]:
    return {"schema": "tags-machine-core.web.llm-status/v1", **request.app.state.llm_client.status()}


@router.post("/translate")
def translate(data: dict[str, Any], request: Request) -> dict[str, Any]:
    texts = data.get("texts")
    if not isinstance(texts, list) or not all(isinstance(item, str) for item in texts):
        raise ApiError(code="invalid_translate_request", message="texts must be a list of strings", status_code=400)
    if len(texts) > MAX_TRANSLATE_TEXTS:
        raise ApiError(
            code="invalid_translate_request",
            message=f"At most {MAX_TRANSLATE_TEXTS} texts per request",
            status_code=400,
        )
    client = request.app.state.llm_client
    provider = str(data.get("provider") or "llm")
    if provider not in ("llm", "google"):
        raise ApiError(code="invalid_translate_request", message="provider must be llm or google", status_code=400)
    if provider == "google":
        # 谷歌翻译不需要配置 LLM，只借用它的缓存库。
        return {
            "schema": "tags-machine-core.web.translations/v1",
            "available": True,
            "translations": google_translate_tags(client.cache, texts),
        }
    try:
        translations = translate_tags(client, texts)
    except LLMError as exc:
        raise ApiError(code="translate_failed", message=str(exc), status_code=502) from exc
    return {
        "schema": "tags-machine-core.web.translations/v1",
        "available": client.available,
        "translations": translations,
    }


def _export_request(data: dict[str, Any]) -> ExportRequest:
    try:
        return ExportRequest.model_validate(data)
    except ValidationError as exc:
        raise ApiError(code="invalid_export_request", message=str(exc), status_code=400) from exc


@router.get("/workspaces/{workspace_id}/recipes/{recipe_id}/exports")
def recipe_exports(workspace_id: str, recipe_id: str, request: Request) -> dict[str, Any]:
    """导出对话框的初始值：建议的作者 id、以前的导出、可对比的已有画风。"""
    info = _workspace(request, workspace_id)
    _get_recipe(request, info, recipe_id)
    try:
        return _service(request).export_defaults(info, recipe_id)
    except ExportError as exc:
        raise ApiError(code="export_unavailable", message=str(exc), status_code=400) from exc


@router.post("/workspaces/{workspace_id}/recipes/{recipe_id}/export/preview")
def preview_export(workspace_id: str, recipe_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    _get_recipe(request, info, recipe_id)
    try:
        return {"preview": _service(request).export_preview(info, recipe_id, _export_request(data))}
    except ExportError as exc:
        raise ApiError(code="invalid_export_request", message=str(exc), status_code=400) from exc


@router.post("/workspaces/{workspace_id}/recipes/{recipe_id}/export")
def export_recipe(workspace_id: str, recipe_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    """写入 design/画风/<目录>。expected_folder 是预览时看到的目录名，变了就拒绝，避免写到没看过的地方。"""
    info = _workspace(request, workspace_id)
    _get_recipe(request, info, recipe_id)
    expected = str(data.get("expected_folder") or "").strip() or None
    try:
        entry = _service(request).export_recipe(info, recipe_id, _export_request(data), expected_folder=expected)
    except ExportConflictError as exc:
        raise ApiError(code="export_conflict", message=str(exc), status_code=409) from exc
    except ExportError as exc:
        raise ApiError(code="export_failed", message=str(exc), status_code=400) from exc
    return {"export": entry}


@router.post("/workspaces/{workspace_id}/recipes/{recipe_id}/artist-test")
def artist_test(workspace_id: str, recipe_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    info = _workspace(request, workspace_id)
    _get_recipe(request, info, recipe_id)
    try:
        settings = ArtistTestSettings.model_validate(data.get("settings") or {})
    except ValidationError as exc:
        raise ApiError(code="invalid_artist_test", message=str(exc), status_code=400) from exc
    try:
        run = _service(request).start_artist_test(info, recipe_id, settings, force=bool(data.get("force")))
    except DuplicateRequestError as exc:
        raise _duplicate_error(exc) from exc
    except ValueError as exc:
        raise ApiError(code="artist_test_failed", message=str(exc), status_code=400) from exc
    return {"schema": "tags-machine-core.web.style-lab-run/v1", "run": _web_run(run)}


@router.post("/workspaces/{workspace_id}/recipes/{recipe_id}/probe")
def recipe_probe(workspace_id: str, recipe_id: str, data: dict[str, Any], request: Request) -> dict[str, Any]:
    """替换角色、消融测试：用保存好的配方的几个变体、同一个种子出图。"""
    info = _workspace(request, workspace_id)
    _get_recipe(request, info, recipe_id)
    try:
        settings = ProbeSettings.model_validate(data.get("settings") or {})
    except ValidationError as exc:
        raise ApiError(code="invalid_probe", message=str(exc), status_code=400) from exc
    try:
        run = _service(request).start_probe(info, recipe_id, settings, force=bool(data.get("force")))
    except DuplicateRequestError as exc:
        raise _duplicate_error(exc) from exc
    except ValueError as exc:
        raise ApiError(code="probe_failed", message=str(exc), status_code=400) from exc
    return {"schema": "tags-machine-core.web.style-lab-run/v1", "run": _web_run(run)}


def _duplicate_error(exc: DuplicateRequestError) -> ApiError:
    """重复请求返回 409，带上上一次的 run，界面可以让用户确认后带 force 重发。"""
    previous = exc.previous
    return ApiError(
        code="duplicate_request",
        message=str(exc),
        status_code=409,
        details={
            "run_id": previous.get("id"),
            "status": previous.get("status"),
            "created_at": previous.get("created_at"),
        },
    )
