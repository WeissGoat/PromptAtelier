"""Preview and commit regeneratable Custom Compare groups without submitting generation jobs."""
from __future__ import annotations

import base64
from collections import Counter, OrderedDict
from copy import deepcopy
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
import uuid

from tags_machine_core.clients.novelai import NovelAIClient, normalize_novelai_model
from tags_machine_core.contracts import RenderRequest
from tags_machine_core.execution import _hydrate_reference_images
from tags_machine_core.style_lab.metadata import resolve_actual_prompts
from tags_machine_core.verification.image_params import read_image_parameters
from .compare_history_diff import digest
from .compare_history_support import SCALAR, plain_recipe
from .compare_v2 import _build_experiment_summary, _now_iso, _template_from_image, tokenize_prompt
from .history_compare_catalog import HistoryCompareCatalog, atomic_write, case_id, file_stamp

CLIENT = NovelAIClient(access_token="")
BASE = {"id": "history_base", "role": "baseline", "visible": True, "order": 0}


def read_image(path):
    meta = read_image_parameters(path)
    p = resolve_actual_prompts(meta["parameters"])
    core = meta["png_text"].get("tags_machine_core") or {}
    if core.get("backend", "novelai") != "novelai":
        raise ValueError("Studio 当前只能重生成 NovelAI 图片")
    p = dict(p)
    for k, flat in (("v4_prompt", "prompt"), ("v4_negative_prompt", "uc")):
        caption = (p.get(k) or {}).get("caption") or {}
        if "base_caption" in caption:
            p[flat] = caption["base_caption"]
    if "prompt" not in p or "seed" not in p:
        raise ValueError("原图缺少提示词或 seed")
    for value in p.get("reference_image_multiple") or []:
        if not isinstance(value, str) or not base64.b64decode(value, validate=True):
            raise ValueError("原图内嵌 Vibe 素材无效")
    model = core.get("model") or p.get("model_name") or meta["png_text"].get("Source")
    if not model:
        raise ValueError("无法确定历史模型")
    tpl, extra = _template_from_image(Path(path), metadata={**meta, "parameters": p})
    tpl.update(prompt=p["prompt"], negative=p.get("uc", p.get("negative_prompt", "")),
               model=normalize_novelai_model(model))
    return tpl, p, extra


def payload(request):
    """Compare the outgoing API payload, allowing only tag separator/spacing normalization."""
    body = CLIENT.build_payload(request)
    # These prompts use comma-delimited tags; retain order, multiplicity and weighting.
    def normal(text):
        return tokenize_prompt(text)
    body["input"] = normal(body["input"])
    params = body["parameters"]
    for key in ("uc", "negative_prompt"):
        if key in params:
            params[key] = normal(params[key])
    for key in ("v4_prompt", "v4_negative_prompt"):
        if key in params:
            params[key]["caption"]["base_caption"] = normal(params[key]["caption"]["base_caption"])
    if not params.get("reference_image_multiple"):
        for k in ("reference_image_multiple", "reference_strength_multiple", "reference_information_extracted_multiple"):
            if not params.get(k):
                params.pop(k, None)
    else:
        # Unspecified information extraction is 1 per reference.
        if not params.get("reference_information_extracted_multiple"):
            params["reference_information_extracted_multiple"] = [1.] * len(params["reference_image_multiple"])
    return body


def expected(image):
    tpl, p, _ = image
    return payload(RenderRequest(backend="novelai", prompt=tpl["prompt"], negative_prompt=tpl["negative"],
                                 model=tpl["model"], seed=tpl["seed"], params=p))


def validate_request(store, case, variant, image, cell):
    prepared = store._build_render_prepared(exp={"id": "preview"}, case=case, variant=variant, cell=cell, output_dir="")
    request = RenderRequest.model_validate(prepared["render_request"])
    actual = payload(_hydrate_reference_images(request))
    target = expected(image)
    mismatches = [k for k in ("model", "input") if actual[k] != target[k]]
    mismatches += [k for k in actual["parameters"].keys() | target["parameters"].keys()
                   if actual["parameters"].get(k) != target["parameters"].get(k)]
    if mismatches:
        raise ValueError("生成请求不一致：" + "、".join(sorted(mismatches)))


def make_variant(group, source, target, temp):
    st, sp, _ = source
    tt, tp, _ = target
    var = {"id": "history_variant", "name": "对比", "role": "variant", "order": 1, "visible": True}
    for name, attr in (("promptDiff", "prompt"), ("negativeDiff", "negative")):
        recipe = plain_recipe(st[attr], tt[attr])
        if recipe is None:
            raise ValueError("此方向的普通配方无法还原提示词顺序")
        if recipe:
            var[name] = {"added": [], "removed": [], **recipe}
    overrides = {}
    for k in group["params"].keys() & SCALAR:
        if k in ("model", "model_name"):
            overrides["model"] = tt["model"]
        elif k in ("scale", "cfg_rescale"):
            overrides[k] = {"mode": "set", "value": tp[k]}
        else:
            overrides[{"sm": "smea", "sm_dyn": "smea_dyn"}.get(k, k)] = tp.get(k)
    if overrides:
        var["paramOverrides"] = overrides
    images = tp.get("reference_image_multiple") or []
    if (sp.get("reference_image_multiple") or []) != images:
        if not images:
            var["vibeOverride"] = {"mode": "off"}
        else:
            paths = []
            for value in images:
                raw = base64.b64decode(value, validate=True)
                if not raw:
                    raise ValueError("目标 Vibe 数据为空")
                path = temp / (sha256(raw).hexdigest() + ".bin")
                path.write_bytes(raw)
                paths.append(str(path))
            var["vibeOverride"] = {"mode": "image_vibe", "paths": paths}
    elif group["params"].keys() & {"reference_strength_multiple", "reference_information_extracted_multiple"}:
        var["vibeOverride"] = {"mode": "adjust_source"}
    vibe = var.get("vibeOverride", {})
    if vibe.get("mode") in ("image_vibe", "adjust_source"):
        for src, dst in (("reference_strength_multiple", "strengths"), ("reference_information_extracted_multiple", "infoExtracted")):
            if tp.get(src):
                vibe[dst] = tp[src]
    return var


@dataclass
class Plan:
    key: str
    direction: str
    revision: str
    members: str
    variant: dict = field(default_factory=dict)
    rows: list = field(default_factory=list)
    assets: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)


class HistoryCompareImport:
    def __init__(self, store, output):
        self.store = store
        self.catalog = HistoryCompareCatalog(output, store.root / "history_cache")
        self.plans = OrderedDict()
        self.failed_previews = {}
        self.lock = Lock()

    @staticmethod
    def _active_group(index, key, group):
        # A retired pair may share a run or a recipe with a future import.
        retired = index.get("retiredHistoryCases", {}).get(key, {})
        if not retired:
            return group
        pairs = [p for p in group["pairs"]
                 if retired.get(case_id(p), {}).get("stamps") != sorted(p["stamps"])]
        return {**group, "pairs": pairs}

    def listing(self):
        self.catalog.refresh()
        index = self.store.get_index()
        existing = {e["id"]: e for e in index["experiments"]}
        items, pending = [], set()
        with self.catalog.lock:
            groups = self.catalog.groups
            state = dict(scanning=self.catalog.running, ready=self.catalog.ready, error=self.catalog.error)
        for key, group in groups.items():
            group = self._active_group(index, key, group)
            if not group["pairs"]:
                continue
            old = existing.get("hc_" + key, {})
            counts = Counter(p["run"] for p in group["pairs"])
            previous = old.get("historyRuns", {})
            with self.lock:
                rejected = self.failed_previews.get(key)
            blocked = bool(rejected and rejected == (self._members(group), old.get("updatedAt", "")))
            if not blocked:
                pending.update(run for run, n in counts.items() if n > previous.get(run, 0))
            items.append(dict(key=key, name=group["title"], artist=Path(group["artist"]).name,
                              rows=sum(counts.values()), runs=len(counts), blocked=blocked,
                              newRows=sum(max(0, n - previous.get(r, 0)) for r, n in counts.items()),
                              experimentId=old.get("id"), artistId=old.get("artistId")))
        return {**state, "retirementsApplied": True, "pendingRuns": len(pending),
                "groups": sorted(items, key=lambda i: (-bool(i["newRows"]), i["artist"], i["name"]))}

    def _existing(self, key):
        path = self.store._experiment_path("hc_" + key)
        return self.store._load_experiment_unlocked("hc_" + key) if path.is_file() else {}

    @staticmethod
    def _members(group):
        return digest([(case_id(p), p["stamps"]) for p in group["pairs"]])

    def _check_direction(self, key, group, side, existing):
        plan = Plan(key, side, existing.get("updatedAt", ""), self._members(group))
        old_cases = {c["id"]: c for c in existing.get("cases", [])}
        variants = existing.get("variants", [])
        baseline = next((v for v in variants if v["id"] == BASE["id"]), BASE)
        with TemporaryDirectory(prefix="compare-vibe-") as temp:
            prototype_error = ""
            for pair in group["pairs"]:
                cid = case_id(pair)
                paths = [pair["left"], pair["right"]]
                stamps = [*pair["stamps"]]
                if pair["baselineSide"] != side:
                    paths.reverse()
                    stamps.reverse()
                base, result = paths
                check = dict(id=cid, run=pair["run"], seed=pair["seed"], base=base, result=result, existing=cid in old_cases)
                plan.checks.append(check)
                try:
                    if [file_stamp(p) for p in paths] != stamps:
                        raise ValueError("原图已改变，请等待历史索引刷新")
                    if cid in old_cases and old_cases[cid].get("historyStamps") != stamps:
                        raise ValueError("已导入的原图发生变化，请核对原实验")
                    source, target = read_image(base), read_image(result)
                    if prototype_error:
                        raise ValueError(prototype_error)
                    if not plan.variant:
                        try:
                            if existing:
                                plan.variant = deepcopy(next(v for v in variants if v["id"] == "history_variant"))
                            else:
                                plan.variant = make_variant(group, source, target, Path(temp))
                        except (ValueError, StopIteration) as exc:
                            prototype_error = str(exc) or "原实验的历史变体已删除"
                            raise ValueError(prototype_error) from exc
                    tpl, _, extra = source
                    case = {"id": cid, "name": f"{Path(pair['run']).name} · {pair['group']} · {pair['seed']}",
                            "template": tpl, "artist": extra.get("artist"), "action": extra.get("action"),
                            "character": extra.get("character"), "historyRun": pair["run"], "historyStamps": stamps}
                    case = old_cases.get(cid, case)
                    cells = existing.get("cells", {}).get(cid, {})
                    runnable = self.store._plan_run_cells(
                        {"cases": [case], "variants": variants or [baseline, plan.variant], "cells": {cid: cells}},
                        variant_ids=[baseline["id"], plan.variant["id"]], skip_completed=False)
                    if runnable["runnableCount"] != 2:
                        raise ValueError("Studio 会跳过无变化或重复的单元格")
                    validate_request(self.store, case, baseline, source, cells.get(baseline["id"], {}))
                    validate_request(self.store, case, plan.variant, target, cells.get(plan.variant["id"], {}))
                    if cid not in old_cases:
                        plan.rows.append((case, base, result))
                except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError) as exc:
                    check["error"] = str(exc)
            if not existing and plan.variant.get("vibeOverride", {}).get("mode") == "image_vibe":
                vibe = plan.variant["vibeOverride"]
                for p in vibe["paths"]:
                    plan.assets[Path(p).name] = Path(p).read_bytes()
                vibe["paths"] = [str((self.store.root / "history_vibes" / Path(p).name).resolve()) for p in vibe["paths"]]
        return plan

    def preview(self, key):
        group = self.catalog.group(key)
        with self.store._lock:
            group = self._active_group(self.store._load_index_unlocked(), key, group)
            if not group["pairs"]:
                raise ValueError("这组历史对比已废弃，请刷新列表")
            existing = self._existing(key)
        if existing:
            choices = [existing["historyDirection"]]
            ids = {v["id"] for v in existing.get("variants", [])}
            if not {BASE["id"], "history_variant"} <= ids:
                raise ValueError("原实验的基准或历史变体已删除")
        else:
            choices = ["B", "A"] if "B → A" in group["label"] else ["A", "B"]
        best = None
        for side in choices:
            plan = self._check_direction(key, group, side, existing)
            failures = sum("error" in row for row in plan.checks)
            if best is None or failures < best[0]:
                best = failures, plan
            if not failures:
                break
        failures, plan = best
        token = None
        with self.lock:
            if failures:
                self.failed_previews[key] = (plan.members, plan.revision)
            else:
                self.failed_previews.pop(key, None)
                if plan.rows:
                    token = uuid.uuid4().hex
                    self.plans[token] = plan
                    while len(self.plans) > 4:
                        self.plans.popitem(last=False)
        vibe = plan.variant.get("vibeOverride") or {}
        recipe = {k: v for k, v in plan.variant.items() if k in {"promptDiff", "negativeDiff", "paramOverrides"}}
        if vibe:
            recipe["vibe"] = {k: v for k, v in vibe.items() if k != "paths"}
            if vibe.get("paths"):
                recipe["vibe"]["references"] = len(vibe["paths"])
        return dict(token=token, direction=plan.direction, rows=plan.checks, failed=failures, recipe=recipe,
                    newRows=len(plan.rows), experimentId=existing.get("id"), artistId=existing.get("artistId"))

    def commit(self, token):
        with self.lock:
            plan = self.plans.get(token)
        if not plan:
            raise ValueError("预览已过期，请重新校验")
        group = self.catalog.group(plan.key)
        store = self.store
        with store._lock:
            group = self._active_group(store._load_index_unlocked(), plan.key, group)
            if self._members(group) != plan.members:
                raise ValueError("分组已有更新，请重新预览")
            for p in group["pairs"]:
                if [file_stamp(p[k]) for k in ("left", "right")] != p["stamps"]:
                    raise ValueError("来源图片已改变，请重新预览")
            exp = self._existing(plan.key)
            if exp.get("updatedAt", "") != plan.revision:
                if exp.get("historyToken") == token:
                    # The experiment and its index are separate atomic JSON writes.
                    # Recover the index if the first confirmation stopped between them.
                    index = store._load_index_unlocked()
                    summary = next((e for e in index["experiments"] if e["id"] == exp["id"]), {})
                    if summary.get("updatedAt") != exp["updatedAt"]:
                        index["experiments"] = [e for e in index["experiments"] if e["id"] != exp["id"]]
                        index["experiments"].append(_build_experiment_summary(exp))
                        store._save_index_unlocked(index)
                    return {"experimentId": exp["id"], "artistId": exp["artistId"], "added": 0}
                raise ValueError("目标实验已更新，请重新预览")
            if exp.get("activeJobId"):
                raise ValueError("目标实验正在出图，请完成后重试")
            if not exp:
                index = store._load_index_unlocked()
                artist = store._find_or_create_artist_unlocked(index, Path(group["artist"]).name, node_ref=group["artist"])
                store._save_index_unlocked(index)
                exp = dict(id="hc_" + plan.key, name=group["title"], description="从 Custom Compare 历史导入",
                           artistId=artist["id"], cases=[], cells={}, activeJobId=None, createdAt=_now_iso(),
                           historyDirection=plan.direction, variants=[
                               {**BASE, "name": f"基准 {plan.direction}"},
                               {**plan.variant, "name": "对比 B" if plan.direction == "A" else "对比 A"}])
            for name, data in plan.assets.items():
                dest = store.root / "history_vibes" / name
                if not dest.exists() or sha256(dest.read_bytes()).hexdigest() != name[:-4]:
                    atomic_write(dest, data)
            for case, base, result in plan.rows:
                exp["cases"].append(case)
                row = exp["cells"][case["id"]] = {}
                for vid, path in ((BASE["id"], base), ("history_variant", result)):
                    row[vid] = {"status": "succeeded", "resultImage": {"path": path, "seed": case["template"]["seed"]}}
            exp["historyToken"] = token
            store._save_experiment_unlocked(exp)
            return {"experimentId": exp["id"], "artistId": exp["artistId"], "added": len(plan.rows)}
