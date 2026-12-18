"""Check representative history pairs against Compare Studio's ordinary recipes."""
import base64
import binascii
from functools import lru_cache
from hashlib import sha256
import json

from tags_machine_core.style_lab.metadata import resolve_actual_prompts
from tags_machine_core.verification.image_params import read_image_parameters
from tags_machine_core.web.services.compare_v2 import apply_tag_diff, compute_tag_diff, normalize_tag, tokenize_prompt


SCALAR = {"scale", "cfg_rescale", "steps", "sampler", "noise_schedule", "model",
          "model_name", "seed", "sm", "sm_dyn", "skip_cfg_above_sigma"}
VIBE = {"reference_image_multiple", "reference_strength_multiple", "reference_information_extracted_multiple"}
EMPTY_REF = (None, [], "〈未记录〉")


@lru_cache(maxsize=256)
def prompts_at(path):
    p = resolve_actual_prompts(read_image_parameters(path)["parameters"])
    result = []
    for key, flat in (("v4_prompt", "prompt"), ("v4_negative_prompt", "uc")):
        caption = (p.get(key) or {}).get("caption") or {}
        text = caption.get("base_caption", p.get(flat))
        if text is None and flat == "prompt":
            raise ValueError("没有可核对的正面提示词")
        result.append(text or "")
    return result


def plain_recipe(source, target):
    """Try Studio's ordinary tag operations and check final tag contents and order."""
    def sequence(text):
        return [normalize_tag(word) for word in tokenize_prompt(text)]

    if sequence(source) == sequence(target):
        return {}
    diff = compute_tag_diff(source, target)
    removed, added = diff["removed"], diff["added"]
    if not removed and not added:  # Studio's planner skips an order-only variant.
        return None
    if sequence(apply_tag_diff(source, diff)) == sequence(target):
        return {k: diff[k] for k in ("added", "removed") if diff[k]}
    n = min(len(removed), len(added))
    recipe = {"replaced": [{"from": a, "to": b} for a, b in zip(removed, added)],
              "removed": removed[n:], "added": added[n:]}
    return recipe if sequence(apply_tag_diff(source, recipe)) == sequence(target) else None


@lru_cache(maxsize=256)
def embedded_refs_match(path, expected_digest):
    try:
        refs = read_image_parameters(path)["parameters"].get("reference_image_multiple")
        if not isinstance(refs, list) or not refs:
            return False
        encoded = json.dumps(refs, ensure_ascii=False, separators=(",", ":")).encode()
        return (sha256(encoded).hexdigest() == expected_digest
                and all(isinstance(v, str) and base64.b64decode(v, validate=True) for v in refs))
    except (OSError, ValueError, binascii.Error):
        return False


def studio_support(exp):
    prompts = exp["prompts"]
    params = exp["params"]
    reasons = []
    if any("移位" in delta or "位置对比" in delta for delta in prompts.values()):
        reasons.append("普通变体没有移位操作，单独改变词序会被批次预览跳过。")
    if any("角色框" in field for field in (*prompts, *params)):
        reasons.append("变体不能改角色框的数量、框内提示词或坐标。")
    if params.keys() & {"width", "height"}:
        reasons.append("宽高沿用底图，无法在变体中单独设置。")
    unknown = []
    for key, values in params.items():
        if key in SCALAR | VIBE | {"width", "height"} or "角色框" in key:
            continue
        if key in {"director_reference_images", "director_references"} and all(v in EMPTY_REF for v in values):
            continue
        unknown.append(key)
    if unknown:
        reasons.append("缺少变体参数：" + "、".join(sorted(unknown)) + "。")
    if reasons:
        return "unsupported", "不支持完整重生成", " ".join(reasons)
    if not prompts and not (params.keys() & (SCALAR | VIBE)):
        return "noop", "无有效差异", "本组没有可单独生成的变化。"

    directions = ["A → B", "B → A"]
    if prompts:
        pair = exp["pairs"][0]
        paths = (pair["left"], pair["right"])
        try:
            a, b = map(prompts_at, paths if pair["baselineSide"] == "A" else reversed(paths))
        except (OSError, ValueError, TypeError, KeyError):
            return "conditional", "待核对原图", "示例的提示词元数据读取失败。"
        directions = [d for d, src, dst in (("A → B", a, b), ("B → A", b, a))
                      if all(plain_recipe(s, t) is not None for s, t in zip(src, dst))]
        if not directions:
            return "conditional", "需自定义文本规则", "首对样本用普通增删、原位替换均未还原目标词序；自定义文本规则需另行验证。"

    if "reference_image_multiple" in params:
        refs = params["reference_image_multiple"]
        pair = exp["pairs"][0]
        a, b = (pair["left"], pair["right"]) if pair["baselineSide"] == "A" else (pair["right"], pair["left"])
        options = []
        for direction, path, target in (("A → B", b, refs[1]), ("B → A", a, refs[0])):
            if direction not in directions:
                continue
            if target in EMPTY_REF:
                options.append((0, direction, "关闭 Vibe"))
            else:
                expected = (target["sha256"] if isinstance(target, dict) and "sha256" in target
                            else sha256(json.dumps(target, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest())
                if embedded_refs_match(path, expected):
                    options.append((1, direction, "从目标历史 PNG 提取已校验的 Vibe 数据，按目标参数配置参考素材"))
        if not options:
            return "conditional", "待核对 Vibe 素材", "可运行方向的目标 PNG 中没有找到与分组记录匹配的内嵌 Vibe。"
        _, direction, action = min(options)
        verified = any(priority == 1 for priority, _, _ in options)
        reason = f"建议 {direction}：{action}。"
        if verified and action == "关闭 Vibe":
            reason += "反向所需的内嵌 Vibe 也已在首对样本中校验。"
        return "supported", "支持 · " + direction, reason
    if len(directions) == 1:
        return "supported", "支持 · " + directions[0], "以箭头起点为基准，仅此方向通过首对样本的普通配方核对。"
    if params.keys() & VIBE:
        return "supported", "支持", "可沿用底图的 Vibe 并调整强度或提取度。"
    return "supported", "支持", "可使用现有变体参数或普通提示词配方；有词差时已核对首对样本的两个方向。"
