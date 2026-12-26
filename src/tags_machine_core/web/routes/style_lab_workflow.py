"""Custom grouping, analysis preparation, and explicitly started snapshot tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import ConfigDict, Field

from tags_machine_core.style_lab.custom_groups import (
    CustomGroups,
    CustomGroupStore,
    GroupConflictError,
)
from tags_machine_core.style_lab.material_tests import MaterialSelection, sample_pairs, select_cards
from tags_machine_core.style_lab.preparation import PreparationService
from tags_machine_core.style_lab.test_plans import PlanOptions, TestPlanService

from ..errors import ApiError
from .novelai import get_novelai_usage
from .style_lab import _library, _service, _shelf, _web_seed, _web_seed_fields, _workspace, library_node

router = APIRouter(prefix="/style-lab/workspaces/{workspace_id}")


def _web_plan(plan):
    result = TestPlanService.public(plan)
    for item in result["items"]:
        item["preview"] = _web_seed_fields(item["preview"])
        if item.get("seeds"):
            item["seeds"] = [_web_seed(seed) for seed in item["seeds"]]
        if item.get("results"):
            item["results"] = [_web_seed_fields(row) for row in item["results"]]
    return result


def _call(action: Callable[[], Any]):
    try:
        return action()
    except GroupConflictError as exc:
        raise ApiError(code="style_lab_conflict", message=str(exc), status_code=409) from exc
    except KeyError as exc:
        raise ApiError(
            code="style_lab_record_not_found", message=str(exc), status_code=404
        ) from exc
    except (ValueError, OSError) as exc:
        raise ApiError(
            code="invalid_style_lab_workflow", message=str(exc), status_code=400
        ) from exc


@router.get("/custom-groups")
def get_groups(workspace_id: str, request: Request):
    info = _workspace(request, workspace_id)
    return _call(lambda: CustomGroupStore(_service(request).store, info).payload())


@router.put("/custom-groups")
def save_groups(workspace_id: str, data: dict[str, Any], request: Request):
    info = _workspace(request, workspace_id)

    def action():
        groups = CustomGroupStore(_service(request).store, info)
        actor = data.get("actor", "user")
        if actor not in {"user", "agent"}:
            raise ValueError("actor 必须是 user 或 agent")
        groups.save(CustomGroups.model_validate(data), actor=actor)
        return groups.payload()

    return _call(action)


@router.get("/analysis-context")
def analysis_context(
    workspace_id: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    info = _workspace(request, workspace_id)
    return _call(lambda: PreparationService(_service(request), info).context(offset, limit))


@router.post("/preparations")
def prepare(workspace_id: str, data: dict[str, Any], request: Request):
    info = _workspace(request, workspace_id)
    return _call(lambda: PreparationService(_service(request), info).apply(data))


@router.get("/preparations/{preparation_id}")
def get_preparation(workspace_id: str, preparation_id: str, request: Request):
    info = _workspace(request, workspace_id)
    return _call(lambda: PreparationService(_service(request), info).get(preparation_id))


@router.post("/test-plans")
def create_test_plan(workspace_id: str, data: dict[str, Any], request: Request):
    info = _workspace(request, workspace_id)
    service = TestPlanService(_service(request), info)
    return _call(lambda: _web_plan(service.create(
        data, _shelf(request).load(), usage=get_novelai_usage(request)
    )))


class MaterialPlanRequest(PlanOptions):
    model_config = ConfigDict(extra="forbid")
    variant_limit: int | None = Field(default=3, ge=0, le=30, strict=True)
    selection: MaterialSelection = Field(default_factory=MaterialSelection)


@router.post("/test-plans/preview")
def preview_material_plan(workspace_id: str, data: MaterialPlanRequest, request: Request):
    info = _workspace(request, workspace_id)
    service = TestPlanService(_service(request), info)

    def preview():
        shelf = _shelf(request).load()
        selection = data.selection
        index = (
            _library(request)
            if selection.character_group is not None or selection.action_group is not None
            else None
        )
        cards = select_cards(index, shelf, selection) if data.variant_limit != 0 else []
        shelf = shelf.model_copy(update={"materials": cards})
        limit = data.variant_limit
        if limit is None:
            limit = max(
                sum(card.role == role for card in cards) for role in ("character", "action")
            )
            if limit > 30:
                raise ValueError("覆盖一轮超过 30 个组合，请缩小人物或动作的取用数量")
        pairs = sample_pairs([card.model_dump() for card in cards], limit) if cards else []
        tags = {}
        for pair in pairs:
            for card in pair:
                key = (card["role"], card["ref"])
                if key in tags:
                    continue
                sections = library_node(card["ref"], card["role"], request)["sections"]
                tags[key] = list(
                    dict.fromkeys(
                        tag
                        for section in sections
                        for tag in section["tags"]
                        if tag and tag not in card["excluded"]
                    )
                )
                if not tags[key]:
                    raise ValueError(f"素材「{card['name']}」没有可填入的词，请检查素材筛选")
        body = data.model_dump(exclude={"selection"})
        body.update(
            variant_limit=limit, include_materials=bool(limit), merge_duplicate_variants=True
        )
        return _web_plan(
            service.create(
                body,
                shelf,
                usage=get_novelai_usage(request),
                selection=selection.model_dump(exclude_none=True),
                one_round=data.variant_limit is None,
                pairs=pairs,
                tags=tags,
            )
        )

    return _call(preview)


@router.get("/test-plans")
def list_test_plans(workspace_id: str, request: Request):
    info = _workspace(request, workspace_id)
    service = TestPlanService(_service(request), info)
    return _call(lambda: {"plans": [_web_plan(plan) for plan in service.list()]})


@router.get("/test-plans/{plan_id}")
def get_test_plan(workspace_id: str, plan_id: str, request: Request):
    info = _workspace(request, workspace_id)
    service = TestPlanService(_service(request), info)
    return _call(lambda: _web_plan(service.get(plan_id)))


@router.post("/test-plans/{plan_id}/start")
def start_test_plan(workspace_id: str, plan_id: str, request: Request):
    info = _workspace(request, workspace_id)
    service = TestPlanService(_service(request), info)
    return _call(lambda: _web_plan(service.start(plan_id)))
