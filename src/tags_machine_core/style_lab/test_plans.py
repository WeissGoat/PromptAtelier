"""Explicit, immutable-snapshot generation plans; preparation never calls this executor."""

from __future__ import annotations

import copy
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .anlas import estimate_plan
from .custom_groups import (
    CustomGroupStore,
    GroupConflictError,
    artifact_path,
    digest,
    image_fingerprint,
)
from .material_tests import item_requests, material_variant
from .output_check import flag_black_results
from .preparation import PreparationService
from .recipe import Recipe, RecipeMaterial
from .regenerate import (
    MAX_REGEN_COUNT,
    RegenSettings,
    build_regen_request,
    expected_diff_keys,
    plan_seeds,
    plan_sizes,
)
from .service import DuplicateRequestError, request_fingerprint
from .workspace import _atomic_write

ACTIVE = {"queued", "running", "cancelling"}
logger = logging.getLogger(__name__)


class TestVariant(BaseModel):
    __test__ = False
    recipe_id: str
    label: str = "角色/动作测试"
    recipe: Recipe


class PlanOptions(BaseModel):
    recipe_ids: list[str] = Field(default_factory=list)
    group_ids: list[str] = Field(default_factory=list)
    include_regenerate: bool = True
    include_baseline: bool = True
    material_size: Literal["source", "random", "portrait", "landscape", "square"] = "source"
    images_per_combination: int = Field(default=1, ge=1, le=MAX_REGEN_COUNT, strict=True)


class TestPlanRequest(PlanOptions):
    __test__ = False
    include_materials: bool = True
    variant_limit: int = Field(default=3, ge=0, le=30)
    variants: list[TestVariant] = Field(default_factory=list)
    expected_materials: list[RecipeMaterial] | None = None
    merge_duplicate_variants: bool = False
    continue_on_drift: bool = True


def _completed_status(items):
    statuses = {item["status"] for item in items}
    if statuses == {"succeeded"}:
        return "succeeded"
    return "partial" if statuses & {"succeeded", "partial"} else "failed"


class TestPlanService:
    __test__ = False

    def __init__(self, service, info):
        self.service, self.info = service, info
        self.store = service.store

    def _path(self, identifier):
        return artifact_path(self.info, "test_plans", identifier)

    def _save(self, plan):
        path = self._path(plan["id"])
        with self.store.lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(path, json.dumps(plan, ensure_ascii=False, indent=2))

    def get(self, identifier):
        with self.store.lock:
            path = self._path(identifier)
            if not path.exists():
                raise KeyError(identifier)
            plan = json.loads(path.read_text(encoding="utf-8"))
            if plan["status"] in ACTIVE:
                try:
                    status = self.service.job_manager.get(plan["job_id"]).status
                except KeyError:
                    status = "interrupted"
                if status not in ACTIVE:
                    plan["status"] = "interrupted"
                    self._save(plan)
            elif plan["status"] in {"succeeded", "partial"}:
                changed = False
                for item in plan["items"]:
                    results = item.get("results") or []
                    if flag_black_results(results):
                        item["status"] = "partial" if any(r["status"] == "succeeded" for r in results) else "failed"
                        changed = True
                if changed:
                    plan["status"] = _completed_status(plan["items"])
                    self._save(plan)
            return plan

    def list(self):
        root = Path(self.info.data_dir) / "test_plans"
        return sorted(
            [self.get(path.stem) for path in root.glob("*.json")],
            key=lambda p: p["created_at"],
            reverse=True,
        )

    @staticmethod
    def public(plan):
        result = copy.deepcopy(plan)
        for item in result["items"]:
            request = item.pop("request", {})
            item["preview"] = {
                key: request.get(key)
                for key in ("prompt", "negative_prompt", "seed", "size", "model")
            }
            params = request.get("params") or {}
            item["preview"]["char_captions"] = (
                (params.get("v4_prompt") or {}).get("caption") or {}
            ).get("char_captions", [])
        return result

    def create(self, data, shelf, *, usage, selection=None, pairs=(), tags=None, one_round=False):
        data = TestPlanRequest.model_validate(data).model_dump(mode="json", by_alias=True)
        expected = data["expected_materials"]
        if expected is not None and expected != [card.model_dump() for card in shelf.materials]:
            raise GroupConflictError("预览期间素材架已变化，请重新预览测试计划")
        with self.store.lock:
            recipes = self.service.recipes(self.info).list()
            selected = set(data.get("recipe_ids") or [])
            group_ids = set(data.get("group_ids") or [])
            doc = CustomGroupStore(self.store, self.info).load()
            known_groups = {group.id for group in doc.groups}
            if group_ids - known_groups:
                raise ValueError("选中的自定义组不存在")
            expanded_groups = group_ids | {
                group.id for group in doc.groups if group.parent_id in group_ids
            }
            for recipe in recipes:
                if (
                    recipe.source_group
                    and recipe.source_group.kind == "custom"
                    and recipe.source_group.id in expanded_groups
                ):
                    selected.add(recipe.id)
            if not selected or selected - {recipe.id for recipe in recipes}:
                raise ValueError("请明确选择存在的配方或包含配方的自定义组")
            limit = int(data.get("variant_limit", 3))
            if not 0 <= limit <= 30:
                raise ValueError("variant_limit 必须在 0 到 30 之间")
            plan = {
                "id": "test_" + uuid.uuid4().hex[:12],
                "status": "draft",
                "created_at": time.time(),
                "job_id": None,
                "recipe_ids": sorted(selected),
                "group_ids": sorted(group_ids),
                "recipes": {},
                "sources": {},
                "shelf": shelf.model_dump(mode="json"),
                "include_materials": data["include_materials"],
                "include_regenerate": data["include_regenerate"],
                "include_baseline": data["include_baseline"],
                "material_size": data["material_size"],
                "selection": selection,
                "one_round": one_round,
                "variant_limit": limit,
                "images_per_combination": data["images_per_combination"],
                "items": [],
                "missing_variants": [],
                "continue_on_drift": data["continue_on_drift"],
            }
            variants = data.get("variants") or []
            if any(variant.get("recipe_id") not in selected for variant in variants):
                raise ValueError("测试变体包含未选中的配方")
            regenerations = {}
            for recipe in sorted(recipes, key=lambda value: value.id):
                if recipe.id not in selected:
                    continue
                state = PreparationService(self.service, self.info).status(recipe)
                if state["status"] != "ready":
                    raise ValueError(
                        f"配方 {recipe.name} 尚不能测试：{state.get('reason') or state['status']}"
                    )
                source = self.service._recipe_source(self.info, recipe)
                plan["recipes"][recipe.id] = {
                    "hash": digest(recipe.model_dump(mode="json", by_alias=True)),
                    "name": recipe.name,
                }
                plan["sources"][source.id] = image_fingerprint(source)
                settings = RegenSettings()
                seed = plan_seeds(settings, source.seed)[0]
                if data["include_regenerate"] and source.id not in regenerations:
                    item = self._item(
                        plan,
                        "regenerate",
                        recipe,
                        source,
                        build_regen_request(source, settings, seed),
                        "原参重生",
                    )
                    item["warnings"] = source.regeneration_warnings()
                    regenerations[source.id] = item["id"]
                dependency = regenerations.get(source.id)
                seen = {}
                if data["include_baseline"]:
                    baseline = self._item(
                        plan,
                        "recipe",
                        recipe,
                        source,
                        self.service.recipe_render_request(self.info, recipe, seed=seed),
                        "配方原图内容",
                        dependency,
                    )
                    dependency = baseline["id"]
                    seen[baseline["request_hash"]] = baseline
                choices = [variant for variant in variants if variant["recipe_id"] == recipe.id]
                if pairs:
                    saved = recipe.model_dump(mode="json", by_alias=True)
                    choices = [material_variant(saved, pair, tags) for pair in pairs]
                if len(choices) > limit:
                    raise ValueError("变体数量超过本计划的 variant_limit")
                if (
                    limit
                    and data.get("include_materials", True)
                    and shelf.materials
                    and not choices
                ):
                    plan["missing_variants"].append(recipe.id)
                count = data["images_per_combination"]
                seeds = plan_seeds(RegenSettings(count=count), seed) if choices and count > 1 else []
                for variant in choices:
                    snapshot = Recipe.model_validate(variant["recipe"])
                    allowed_content = {"name", "subject", "character", "materials", "notes"}
                    saved_values = recipe.model_dump(mode="json", by_alias=True)
                    snapshot_values = snapshot.model_dump(mode="json", by_alias=True)
                    if any(
                        snapshot_values[key] != value
                        for key, value in saved_values.items()
                        if key not in allowed_content
                    ):
                        raise ValueError("变体只能改测试内容，不能更换配方、源图或画风签名")
                    allowed = {
                        (material.role, material.ref): material for material in shelf.materials
                    }
                    if data.get("include_materials", True):
                        if shelf.materials and not snapshot.materials:
                            raise ValueError("素材变体必须记录本次使用的卡片与 exclusions")
                        for material in snapshot.materials:
                            if (material.role, material.ref) not in allowed or material != allowed[
                                (material.role, material.ref)
                            ]:
                                raise ValueError("变体素材及 exclusions 必须来自本次素材架快照")
                    sizes = [
                        {"width": size[0], "height": size[1]}
                        for size in plan_sizes(data["material_size"], count) if size is not None
                    ]
                    request = self.service.recipe_render_request(
                        self.info, snapshot, seed=seed, **(sizes[0] if sizes else {})
                    )
                    label = str(variant.get("label") or "角色/动作测试")
                    requests = item_requests({"request": request, "seeds": seeds, "sizes": sizes})
                    match = seen.get(request_fingerprint("recipe", requests))
                    if match is not None:
                        if not data["merge_duplicate_variants"]:
                            raise ValueError("变体与原图内容或其他变体重复，请提供不同测试内容")
                        match.setdefault("matching_variants", []).append(label)
                        continue
                    item = self._item(
                        plan,
                        "recipe",
                        snapshot,
                        source,
                        request,
                        label,
                        dependency,
                        seeds=seeds,
                        sizes=sizes,
                    )
                    item["role"] = "variant"
                    seen[item["request_hash"]] = item
            if not plan["items"]:
                raise ValueError("没有可执行的测试项，请选择原参重生、配方原图测试或可用的角色/动作素材")
            if plan["missing_variants"]:
                plan["status"] = "awaiting_content"
            plan["estimated_count"] = sum(max(1, len(item["seeds"])) for item in plan["items"])
            reusable_ids = {item["id"] for item in plan["items"] if self._reusable(item)}
            plan["reuse_count"] = sum(
                max(1, len(item["seeds"])) for item in plan["items"] if item["id"] in reusable_ids
            )
            plan["anlas_estimate"] = estimate_plan(plan, reusable_ids, usage)
            self._save(plan)
            return plan

    def _item(self, plan, kind, recipe, source, request, label, dependency=None, *, seeds=(), sizes=()):
        item = {
            "id": "item_" + uuid.uuid4().hex[:10],
            "kind": kind,
            "recipe_id": recipe.id,
            "source_image_id": source.id,
            "source_fingerprint": image_fingerprint(source),
            "label": label,
            "role": "regenerate" if kind == "regenerate" else "baseline",
            "dependency": dependency,
            "status": "pending",
            "request": request,
            "seeds": list(seeds),
            "sizes": list(sizes),
            "recipe_snapshot": recipe.model_dump(mode="json", by_alias=True)
            if kind == "recipe"
            else None,
        }
        item["request_hash"] = request_fingerprint(kind, item_requests(item))
        plan["items"].append(item)
        return item

    @staticmethod
    def _same_source(item, run):
        if run.get("source_fingerprint") is not None:
            return run["source_fingerprint"] == item["source_fingerprint"]
        # Older single-image regenerations only recorded the path and start time.
        if item["kind"] != "regenerate" or run.get("test_plan_id"):
            return False
        path = item["request"]["meta"]["source_image_path"]
        return (
            (run.get("source") or {}).get("path") == path
            and Path(path).stat().st_mtime <= run.get("created_at", 0)
        )

    def _reusable(self, item):
        for run in self.store.list_runs(self.info, image_id=item["source_image_id"]):
            if (
                run.get("request_hash") == item["request_hash"]
                and run.get("status") == "succeeded"
                and self._same_source(item, run)
                and run.get("items")
                and all(Path(result.get("image_path") or "").is_file() for result in run["items"])
            ):
                run = self.service.reconcile_run(self.info, run)
                if run["status"] == "succeeded":
                    return run
        return None

    def start(self, identifier):
        with self.store.lock:
            plan = self.get(identifier)
            if plan["status"] in ACTIVE or plan["status"] == "succeeded":
                return plan
            if plan["missing_variants"]:
                raise ValueError(
                    "素材测试内容尚未准备；先由 Agent/编辑器准备变体，或新建仅基准测试计划"
                )
            for recipe_id, reference in plan["recipes"].items():
                recipe = self.service.recipes(self.info).get(recipe_id)
                if digest(recipe.model_dump(mode="json", by_alias=True)) != reference["hash"]:
                    raise GroupConflictError("配方内容已变化，请重新建立测试计划")
            for source_id, fingerprint in plan["sources"].items():
                source = self.store.find_image(self.info, source_id)
                if image_fingerprint(source) != fingerprint:
                    raise GroupConflictError("代表源图已变化，请重扫后重新建立测试计划")
            plan["status"] = "queued"
            # Hold the shared store lock until job_id and the initial plan are durable.
            job = self.service.job_manager.submit(
                "style_lab_test_plan", lambda ctx: self._execute(identifier, ctx)
            )
            plan["job_id"] = job.id
            self._save(plan)
            return plan

    def _execute(self, identifier, ctx):
        with self.store.lock:
            plan = self.get(identifier)
        plan["status"] = "running"
        self._save(plan)
        by_id = {item["id"]: item for item in plan["items"]}
        try:
            for item in plan["items"]:
                if ctx.cancel_requested:
                    plan["status"] = "cancelled"
                    break
                dependency = by_id.get(item.get("dependency"))
                if dependency and (
                    dependency["status"] != "succeeded" or dependency.get("blocks_following")
                ):
                    item.update(status="skipped", error="前置原参/基准测试未通过，需先检查")
                    self._save(plan)
                    continue
                try:
                    item.pop("error", None)
                    run = self._existing_or_submit(plan, item)
                    item.update(status="running", run_id=run["id"])
                    self._save(plan)
                    while run["status"] in ACTIVE:
                        if (
                            ctx.cancel_requested
                            and run.get("test_plan_id") == identifier
                            and run.get("job_id")
                        ):
                            self.service.job_manager.cancel(run["job_id"])
                        self.service.job_manager.wait(run["job_id"], timeout=0.2)
                        run = self.service.reconcile_run(
                            self.info, self.store.get_run(self.info, run["id"])
                        )
                    item.update(status=run["status"], results=run["items"])
                    if item["kind"] == "regenerate":
                        item["blocks_following"] = not plan["continue_on_drift"] and any(
                            (result.get("compare") or {}).get("verdict") != "match"
                            for result in run["items"]
                        )
                except Exception as exc:
                    logger.exception("Style Lab test item failed: %s", item["id"])
                    item.update(status="failed", error=str(exc))
                self._save(plan)
                ctx.set_result(self.public(plan))
            if plan["status"] != "cancelled":
                plan["status"] = _completed_status(plan["items"])
        except Exception as exc:
            logger.exception("Style Lab test plan failed: %s", identifier)
            plan.update(status="failed", error=str(exc))
        plan["finished_at"] = time.time()
        self._save(plan)
        return self.public(plan)

    def _existing_or_submit(self, plan, item):
        # Recover the previously linked run before considering a new submission.
        run = None
        if item.get("run_id"):
            try:
                run = self.service.reconcile_run(
                    self.info, self.store.get_run(self.info, item["run_id"])
                )
            except KeyError:
                run = None
            if run and (
                run["status"] in ACTIVE
                or (
                    run["status"] == "succeeded"
                    and run.get("items")
                    and all(
                        Path(result.get("image_path") or "").is_file() for result in run["items"]
                    )
                )
            ):
                return run
        source = self.store.find_image(self.info, item["source_image_id"])
        if image_fingerprint(source) != item["source_fingerprint"]:
            raise ValueError("执行期间源图发生变化，已停止该项")
        reusable = self._reusable(item)
        if reusable:
            item["reused"] = True
            return self._reuse_record(plan, item, reusable)
        recipe = item["recipe_snapshot"]
        extra = {
            "test_plan_id": plan["id"],
            "test_label": item["label"],
            "recipe_snapshot": recipe,
            "source_fingerprint": item["source_fingerprint"],
        }
        if recipe:
            extra["recipe"] = {key: recipe[key] for key in ("id", "name", "version")}
        requests = item_requests(item)
        seeds = [request["seed"] for request in requests]
        completed = {}
        if run and len(requests) > 1 and run.get("request_hash") == item["request_hash"]:
            completed = {
                row["seed"]: row for row in run["items"]
                if row["status"] == "succeeded" and Path(row.get("image_path") or "").is_file()
            }
        settings = RegenSettings(count=len(requests))
        if item.get("sizes"):
            if plan["material_size"] == "random":
                settings = RegenSettings(count=len(requests), size_mode="random")
            else:
                settings = RegenSettings(count=len(requests), size_mode="custom", **item["sizes"][0])
        kwargs = {
            "kind": item["kind"],
            "settings": settings,
            "seeds": seeds,
            "requests": requests,
            "item_meta": [completed.get(seed, {}) for seed in seeds] if completed else None,
            "expected": sorted(expected_diff_keys(settings, source)),
            "extra": extra,
        }
        try:
            return self.service._start_run(self.info, source, **kwargs)
        except DuplicateRequestError as exc:
            previous = self.service.reconcile_run(self.info, exc.previous)
            if previous["status"] in ACTIVE:
                return previous
            if (
                previous["status"] == "succeeded"
                and previous.get("items")
                and all(
                    Path(result.get("image_path") or "").is_file() for result in previous["items"]
                )
                and (
                    self._same_source(item, previous)
                    if item["kind"] == "regenerate"
                    else Path(source.path).stat().st_mtime <= previous.get("created_at", 0)
                )
            ):
                item["reused"] = True
                return self._reuse_record(plan, item, previous)
            # An invalid or missing previous result cannot satisfy an explicitly started test.
            return self.service._start_run(self.info, source, **kwargs, force=True)

    def _reuse_record(self, plan, item, previous):
        # Keep reused images discoverable from the selected recipe's own history.
        run = copy.deepcopy(previous)
        run_id, _ = self.store.new_run_dir(self.info)
        run.update(
            id=run_id,
            job_id=None,
            created_at=time.time(),
            finished_at=time.time(),
            test_plan_id=plan["id"],
            test_label=item["label"],
            reuse_of_run_id=previous["id"],
            source_fingerprint=item["source_fingerprint"],
            recipe_snapshot=item["recipe_snapshot"],
        )
        if item["recipe_snapshot"]:
            run["recipe"] = {key: item["recipe_snapshot"][key] for key in ("id", "name", "version")}
        self.store.save_run(self.info, run)
        return run
