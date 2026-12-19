from __future__ import annotations

from tags_machine_core import background

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError

from tags_machine_core.web.errors import ApiError
from tags_machine_core.web.services.node_workspace import NodeWorkspace
from tags_machine_core.web.services.node_save_preview_store import (
    SavePreviewExpiredError,
    SourceChangedError,
)
from tags_machine_core.web.services.node_library import DEDUPE_ROLES, node_library_index


router = APIRouter()


def _workspace(request: Request) -> NodeWorkspace:
    return request.app.state.node_workspace


def _save_previews(request: Request):
    return request.app.state.node_save_previews


@router.get("/nodes")
def list_nodes(
    role: str,
    request: Request,
    q: str | None = None,
    offset: int = 0,
    limit: int = 20,
    dedupe: bool = False,
    sort: str = "updated",
) -> dict:
    offset = max(0, offset)
    limit = max(1, min(limit, 500))
    if dedupe and role in DEDUPE_ROLES:
        result = node_library_index(request).search(
            role,
            q or "",
            offset=offset,
            limit=limit,
            sort=sort,
        )
        nodes = result["nodes"]
        has_more = result["has_more"]
    else:
        nodes, has_more = _workspace(request).list_nodes_page(
            role,
            query=q,
            offset=offset,
            limit=limit,
            sort=sort,
        )
    return {
        "schema": "tags-machine-core.web.node-list/v1",
        "role": role,
        "nodes": nodes,
        "offset": offset,
        "limit": limit,
        "has_more": has_more,
    }


@router.get("/nodes/read")
def read_node(ref: str, request: Request, role: str | None = None) -> dict:
    try:
        return _workspace(request).read_node(ref, role=role)
    except ValueError as exc:
        raise ApiError(code="invalid_node_ref", message=str(exc), status_code=400) from exc
    except FileNotFoundError as exc:
        raise ApiError(code="node_not_found", message=str(exc), status_code=404) from exc


@router.get("/nodes/preview-image")
def node_preview_image(ref: str, request: Request, size: int = 320) -> FileResponse:
    """节点预览图；size=0 返回原图（点开看大图），其他值返回缓存的缩略图。没有图时 404，前端显示占位。"""
    try:
        image = _workspace(request).preview_image(ref)
    except ValueError as exc:
        raise ApiError(code="invalid_node_ref", message=str(exc), status_code=400) from exc
    if image is None:
        raise ApiError(code="node_preview_not_found", message=f"No preview image for {ref}", status_code=404)
    headers = {"Cache-Control": "private, max-age=300"}
    if size <= 0:
        return FileResponse(image, headers=headers)
    try:
        thumb = request.app.state.result_index.thumbnail_for(image, size)
    except OSError as exc:
        raise ApiError(code="thumbnail_failed", message=str(exc), status_code=400) from exc
    media_type = "image/webp" if thumb.suffix.lower() == ".webp" else None
    return FileResponse(thumb, media_type=media_type, headers=headers)


@router.post("/nodes/preview")
def preview_node(data: dict, request: Request) -> dict:
    node = data.get("node")
    if not isinstance(node, dict):
        raise ApiError(code="invalid_node", message="nodes/preview requires node", status_code=400)
    try:
        return _workspace(request).preview_node(node)
    except ValidationError as exc:
        raise ApiError(code="invalid_node", message=str(exc), status_code=400) from exc


@router.post("/nodes/editor-preview")
def preview_node_editor(data: dict, request: Request) -> dict:
    ref = str(data.get("ref") or "").strip()
    role = str(data.get("role") or "").strip()
    values = data.get("values")
    if not ref or not role or not isinstance(values, dict):
        raise ApiError(code="invalid_editor_values", message="nodes/editor-preview requires ref, role and values", status_code=400)
    try:
        return _workspace(request).preview_editor(ref, role=role, values=values)
    except (ValidationError, ValueError) as exc:
        raise ApiError(code="invalid_editor_values", message=str(exc), status_code=400) from exc


@router.post("/nodes/save-preview")
def preview_node_save(data: dict, request: Request) -> dict:
    ref = str(data.get("ref") or "").strip()
    role = str(data.get("role") or "").strip()
    values = data.get("values")
    if not ref or not role or not isinstance(values, dict):
        raise ApiError(code="invalid_editor_values", message="nodes/save-preview requires ref, role and values", status_code=400)
    try:
        node, mutations = _workspace(request).preview_file_mutations(ref, role=role, values=values)
        preview = _save_previews(request).create(
            ref=str(_workspace(request).resolve_node_path(ref)),
            role=role,
            node=node,
            mutations=mutations,
        )
        return {
            "schema": "tags-machine-core.web.node-save-preview/v1",
            "preview_id": preview.preview_id,
            "node": node.model_dump(mode="json"),
            "files": [
                _workspace(request).mutation_payload(mutation, node_dir=preview.ref)
                for mutation in mutations
            ],
            "warnings": [],
            "expires_at": preview.expires_at,
        }
    except (ValidationError, ValueError) as exc:
        raise ApiError(code="invalid_editor_values", message=str(exc), status_code=400) from exc


@router.get("/nodes/source-files")
def read_source_files(ref: str, request: Request) -> dict:
    try:
        return {
            "schema": "tags-machine-core.web.node-source-files/v1",
            "ref": str(_workspace(request).resolve_node_path(ref)),
            "files": _workspace(request).source_files(ref),
            "background": background.edit_info(_workspace(request).resolve_node_path(ref)),
        }
    except FileNotFoundError as exc:
        raise ApiError(code="node_not_found", message=str(exc), status_code=404) from exc
    except ValueError as exc:
        raise ApiError(code="invalid_node_ref", message=str(exc), status_code=400) from exc


@router.post("/nodes/source-save-preview")
def preview_source_save(data: dict, request: Request) -> dict:
    """直接改源文件文本的保存预览；确认写入同样走 /nodes/save-commit。"""
    ref = str(data.get("ref") or "").strip()
    role = str(data.get("role") or "").strip()
    files = data.get("files")
    if not ref or not role or not isinstance(files, list):
        raise ApiError(code="invalid_source_files", message="nodes/source-save-preview requires ref, role and files", status_code=400)
    workspace = _workspace(request)
    try:
        mutations = workspace.preview_source_mutations(ref, [item for item in files if isinstance(item, dict)])
        node_dir = str(workspace.resolve_node_path(ref))
        info = background.edit_info(Path(node_dir))
        scope = data.get("scope", "")
        warnings = []
        if info:
            if len(mutations) != 1 or mutations[0].path.name != "tags.txt":
                raise ValueError("背景编辑仅支持 tags.txt")
            if scope not in ("entry", "shared") or data.get("version") != info["version"]:
                raise ValueError("请重新打开背景源文件并选择修改范围")
            if files[0].get("sha256") != mutations[0].before_sha256:
                raise ValueError("背景已更改，请重新读取")
            count = len(info["affected"])
            warnings = [f"修改共享背景，影响 {count} 个入口" if scope == "shared" else "仅修改当前入口"]
        preview = _save_previews(request).create(
            ref=node_dir,
            role=role,
            node=workspace.read_runtime_node(node_dir, role=role),
            mutations=mutations,
        )
        preview.background = info
        preview.scope = scope
    except FileNotFoundError as exc:
        raise ApiError(code="node_not_found", message=str(exc), status_code=404) from exc
    except (ValidationError, ValueError) as exc:
        raise ApiError(code="invalid_source_files", message=str(exc), status_code=400) from exc
    return {
        "schema": "tags-machine-core.web.node-save-preview/v1",
        "preview_id": preview.preview_id,
        "node": preview.node.model_dump(mode="json"),
        "files": [workspace.mutation_payload(mutation, node_dir=preview.ref) for mutation in mutations],
        "warnings": warnings,
        "expires_at": preview.expires_at,
    }


@router.put("/nodes/save-commit")
def commit_node_save(data: dict, request: Request) -> dict:
    preview_id = str(data.get("preview_id") or "").strip()
    if not preview_id:
        raise ApiError(code="save_preview_required", message="nodes/save-commit requires preview_id", status_code=400)
    try:
        preview = _save_previews(request).get(preview_id)
        _workspace(request).commit_preview(preview)
        _save_previews(request).consume(preview_id)
        return _workspace(request).read_node(preview.ref, role=preview.role)
    except SavePreviewExpiredError as exc:
        raise ApiError(code="save_preview_expired", message=str(exc), status_code=409) from exc
    except (SourceChangedError, ValueError) as exc:
        raise ApiError(code="source_changed", message=str(exc), status_code=409) from exc
    except OSError as exc:
        raise ApiError(code="source_write_failed", message=str(exc), status_code=500) from exc


@router.put("/nodes/save")
def save_node(data: dict, request: Request) -> dict:
    ref = str(data.get("ref") or "").strip()
    node = data.get("node")
    if not ref or not isinstance(node, dict):
        raise ApiError(code="invalid_node", message="nodes/save requires ref and node", status_code=400)
    try:
        return _workspace(request).save_node(ref, node)
    except (ValidationError, ValueError) as exc:
        raise ApiError(code="invalid_node", message=str(exc), status_code=400) from exc
