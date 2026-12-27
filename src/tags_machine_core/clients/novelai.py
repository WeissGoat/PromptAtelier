from __future__ import annotations

import io
import os
import re
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# 确保能优先从 refactor/vendor/ai-image-gateway 导入包
_VENDOR_GATEWAY = Path(__file__).resolve().parents[3] / "vendor" / "ai-image-gateway"
if _VENDOR_GATEWAY.exists() and str(_VENDOR_GATEWAY) not in sys.path:
    sys.path.insert(0, str(_VENDOR_GATEWAY))

import requests
from ai_image_gateway.providers.novelai.browser import BROWSER_HEADERS, trace_headers
from requests.adapters import HTTPAdapter, Retry

from tags_machine_core.contracts import RenderRequest
from tags_machine_core.json_tools import sanitize_json_for_display
from tags_machine_core.novelai_seeds import novelai_seed



IMAGE_BASE_URL = "https://image.novelai.net"
# 和 ai-image-gateway 共用一份，照着官网前端的请求头发
NOVELAI_WEB_HEADERS = BROWSER_HEADERS

EMPTY_OPTIONAL_PARAMETER_KEYS = {
    "reference_image_multiple",
    "reference_information_extracted_multiple",
    "reference_strength_multiple",
    "director_reference_images",
    "director_references",
}

REQUEST_PARAMETER_KEYS = {
    "add_original_image",
    "cfg_rescale",
    "controlnet_condition",
    "controlnet_model",
    "controlnet_strength",
    "characterPrompts",
    "deliberate_euler_ancestral_bug",
    "director_reference_images",
    "dynamic_thresholding",
    "extra_noise_seed",
    "height",
    "image",
    "inpaintImg2ImgStrength",
    "legacy",
    "legacy_uc",
    "legacy_v3_extend",
    "mask",
    "n_samples",
    "negative_prompt",
    "noise",
    "noise_schedule",
    "normalize_reference_strength_multiple",
    "params_version",
    "prefer_brownian",
    "qualityPresetId",
    "qualityToggle",
    "reference_image_multiple",
    "reference_information_extracted_multiple",
    "reference_strength_multiple",
    "sampler",
    "scale",
    "seed",
    "skip_cfg_above_sigma",
    "sm",
    "sm_dyn",
    "steps",
    "straight_alpha",
    "strength",
    "uc",
    "ucPreset",
    "ucPresetId",
    "uncond_scale",
    "use_coords",
    "v4_negative_prompt",
    "v4_prompt",
    "width",
}


class NovelAIClientError(RuntimeError):
    def __init__(self, status_code: int, response_text: str, sanitized_payload: dict[str, Any]):
        self.status_code = status_code
        self.response_text = response_text
        self.sanitized_payload = sanitized_payload
        super().__init__(
            f"NovelAI request failed with HTTP {status_code}: {response_text[:300]}"
        )


class FixedIntervalRetry(Retry):
    def __init__(self, *args, retry_interval: float = 0.0, **kwargs):
        super().__init__(*args, **kwargs)
        self.retry_interval = retry_interval

    def new(self, **kw):
        retry = super().new(**kw)
        retry.retry_interval = self.retry_interval
        return retry

    def get_backoff_time(self) -> float:
        return float(self.retry_interval)


VALID_NOVELAI_MODELS = {
    "nai-diffusion-5-full",
    "nai-diffusion-5-curated",
    "nai-diffusion-5-full-medium",
    "nai-diffusion-4-5-full",
    "nai-diffusion-4-5-curated",
    "nai-diffusion-4-full",
    "nai-diffusion-4-curated-preview",
    "nai-diffusion-3",
    "nai-diffusion-furry-3",
    "safe-diffusion",
    "nai-diffusion",
    "nai-diffusion-2",
}

DEFAULT_NOVELAI_MODEL = "nai-diffusion-4-5-full"


# PNG 的 Source 形如 "NovelAI Diffusion V5 DB276663"：V4 起不再写 Curated / Full，只能靠末尾的模型哈希区分。
# 这些哈希是实测得来的（2026-10-11 用对应模型出图后读回 Source）。
# 照抄 novelai.net 前端按 Source 认模型的表（_app 包里的 Source -> model 函数，2026-10-11 核对）。
# V4 起 Source 只写 "NovelAI Diffusion V5 DB276663" 这样的代际 + 模型哈希，不写 Curated / Full。
NOVELAI_SOURCE_HASH_MODELS = {
    "V5": {
        "657484A5": "nai-diffusion-5-full",
        "0ADF9AB7": "nai-diffusion-5-full",
        "DB276663": "nai-diffusion-5-curated",
        "93F4BD30": "nai-diffusion-5-full-medium",
        "70AB5786": "nai-diffusion-5-full-medium",
    },
    "V4.5": {
        "4BDE2A90": "nai-diffusion-4-5-full",
        "1229B44F": "nai-diffusion-4-5-full",
        "B9F340FD": "nai-diffusion-4-5-full",
        "F3D95188": "nai-diffusion-4-5-full",
        "C02D4F98": "nai-diffusion-4-5-curated",
        "5AB81C7C": "nai-diffusion-4-5-curated",
        "B5A2A797": "nai-diffusion-4-5-curated",
    },
    "V4": {
        "37442FCA": "nai-diffusion-4-full",
        "4F49EC75": "nai-diffusion-4-full",
        "CA4B7203": "nai-diffusion-4-full",
        "79F47848": "nai-diffusion-4-full",
        "F6302A9D": "nai-diffusion-4-full",
        "7ABFFA2A": "nai-diffusion-4-curated-preview",
        "C1CCBA86": "nai-diffusion-4-curated-preview",
        "770A9E12": "nai-diffusion-4-curated-preview",
        # 官网把写成 V4 的这两个哈希也认作 V4.5 Curated。
        "5AB81C7C": "nai-diffusion-4-5-curated",
        "B5A2A797": "nai-diffusion-4-5-curated",
    },
}
# 哈希没登记时官网的兜底：V5 当 Curated，V4.5 当 V4.5 Curated，其余 V4 当 V4 Curated Preview。
_SOURCE_GENERATION_FALLBACK = {
    "V5": "nai-diffusion-5-curated",
    "V4.5": "nai-diffusion-4-5-curated",
    "V4": "nai-diffusion-4-curated-preview",
}
_SOURCE_HASH_RE = re.compile(r"\b([0-9A-Fa-f]{8})\s*$")


def source_label_hash(label: str | None) -> str | None:
    match = _SOURCE_HASH_RE.search(str(label or "").strip())
    return match.group(1).upper() if match else None


def _source_generation(label: str) -> str | None:
    if "NovelAI Diffusion V5" in label:
        return "V5"
    if "NovelAI Diffusion V4.5" in label or "DiffusionModelMetaName.NAIv4next" in label:
        return "V4.5"
    if "NovelAI Diffusion V4" in label:
        return "V4"
    return None


def model_from_source_label(label: str | None, *, fallback: bool = True) -> str | None:
    """按 Source 认出模型，规则同 novelai.net。哈希没登记时按官网兜底；fallback=False 时返回 None。"""
    text = str(label or "").strip()
    generation = _source_generation(text)
    if not generation:
        return None
    model = NOVELAI_SOURCE_HASH_MODELS[generation].get(source_label_hash(text) or "")
    if model or not fallback:
        return model
    return _SOURCE_GENERATION_FALLBACK[generation]


def normalize_novelai_model(raw_model: str | None, default: str = DEFAULT_NOVELAI_MODEL) -> str:
    if not raw_model:
        return default

    cleaned = str(raw_model).strip()
    if not cleaned:
        return default

    lower = cleaned.lower()

    if lower in VALID_NOVELAI_MODELS:
        return lower

    # inpaint/infill 需要保留 -inpainting 后缀；v5 的 curated 与 full 共用 full 的 inpainting 模型
    # (与 Auto-NovelAI-Refactor 一致)。
    if lower.endswith("-inpainting"):
        base = normalize_novelai_model(lower[: -len("-inpainting")], default="")
        if base.startswith("nai-diffusion-5"):
            return "nai-diffusion-5-full-inpainting"
        if base.startswith("nai-diffusion-4"):
            return f"{base}-inpainting"

    if "furry" in lower:
        return "nai-diffusion-furry-3"

    if "v5" in lower or ("diffusion" in lower and "5" in lower and "4" not in lower):
        if "medium" in lower:
            return "nai-diffusion-5-full-medium"
        if "curated" in lower:
            return "nai-diffusion-5-curated"
        return "nai-diffusion-5-full"

    if "4.5" in lower or "4-5" in lower or "v4.5" in lower:
        if "curated" in lower:
            return "nai-diffusion-4-5-curated"
        return "nai-diffusion-4-5-full"

    if "v4" in lower or "diffusion 4" in lower or "diffusion-4" in lower or "4-full" in lower or "4-curated" in lower:
        if "curated" in lower:
            return "nai-diffusion-4-curated-preview"
        return "nai-diffusion-4-full"

    if "v3" in lower or "diffusion 3" in lower or "diffusion-3" in lower:
        return "nai-diffusion-3"

    if "safe" in lower:
        return "safe-diffusion"
    if "v2" in lower or "diffusion-2" in lower:
        return "nai-diffusion-2"
    if "v1" in lower:
        return "nai-diffusion"

    return default


@dataclass(frozen=True)
class NovelAIImage:
    filename: str
    content: bytes


@dataclass
class NovelAIClient:
    access_token: str
    base_url: str = IMAGE_BASE_URL
    timeout: int = 120
    retry: int = 3
    retry_interval: float | None = None
    http_client: Any | None = None

    def build_payload(self, request: RenderRequest) -> dict[str, Any]:
        return {
            "input": request.prompt,
            "model": normalize_novelai_model(request.model),
            "action": request.meta.get("action", "generate"),
            "parameters": self._request_parameters(request),
            # 官网前端每次出图都带（写死为 true，与是否在试用无关）
            "use_new_shared_trial": True,
        }

    def generate_image_zip(self, request: RenderRequest) -> bytes:
        session = self._session()
        payload = self.build_payload(request)
        response = session.post(
            f"{self.base_url}/ai/generate-image",
            json=payload,
            headers={
                **NOVELAI_WEB_HEADERS,
                **trace_headers(),
                "Authorization": f"Bearer {self.access_token}",
            },
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            # 失败时保留足够调试信息，但不要把图片 base64 原样塞进异常/日志。
            raise NovelAIClientError(
                status_code=response.status_code,
                response_text=response.text,
                sanitized_payload=sanitize_json_for_display(payload),
            )
        response.raise_for_status()
        return response.content

    def generate_images(self, request: RenderRequest) -> list[NovelAIImage]:
        zipped_bytes = self.generate_image_zip(request)
        with zipfile.ZipFile(io.BytesIO(zipped_bytes)) as zipped:
            return [
                NovelAIImage(filename=info.filename, content=zipped.read(info))
                for info in zipped.infolist()
                if not info.is_dir()
            ]

    def generate_image_bytes(self, request: RenderRequest) -> list[bytes]:
        return [image.content for image in self.generate_images(request)]

    def _session(self):
        if self.http_client is not None:
            return self.http_client
        # 只对网络抖动和限流做有限重试，业务错误直接抛出。
        if self.retry <= 1:
            return requests
        retry_class = FixedIntervalRetry if self.retry_interval is not None else Retry
        retry_kwargs = {}
        if self.retry_interval is not None:
            retry_kwargs["retry_interval"] = self.retry_interval
        retries = retry_class(
            total=self.retry,
            backoff_factor=0 if self.retry_interval is not None else 1,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["POST"],
            **retry_kwargs,
        )
        session = requests.Session()
        session.mount("https://", HTTPAdapter(max_retries=retries))
        return session

    def _request_parameters(self, request: RenderRequest) -> dict[str, Any]:
        parameters: dict[str, Any] = {}
        for key, value in request.params.items():
            # 旧 tags_machine 通过 Metadata.model_dump(exclude_none=True) 发请求；
            # PNG 里的调试/响应字段不能原样发给 NovelAI。
            if key not in REQUEST_PARAMETER_KEYS:
                continue
            if value is None:
                continue
            if key in EMPTY_OPTIONAL_PARAMETER_KEYS and value == []:
                continue
            parameters[key] = novelai_seed(value, key) if key in {"seed", "extra_noise_seed"} else value
        if "seed" not in parameters and request.seed is not None:
            parameters["seed"] = novelai_seed(request.seed)

        model = normalize_novelai_model(request.model)
        negative = request.negative_prompt
        if not negative:
            negative = str(request.params.get("negative_prompt") or request.params.get("uc") or "")
            if not negative and isinstance(request.params.get("v4_negative_prompt"), dict):
                v4_cap = request.params["v4_negative_prompt"].get("caption")
                if isinstance(v4_cap, dict):
                    negative = str(v4_cap.get("base_caption") or "")

        if "nai-diffusion-4" in model or "nai-diffusion-5" in model:
            parameters.setdefault("params_version", 4)
            if "v4_prompt" not in parameters or not isinstance(parameters.get("v4_prompt"), dict):
                parameters["v4_prompt"] = {
                    "caption": {"base_caption": request.prompt, "char_captions": []},
                    "use_coords": False,
                    "use_order": True,
                }
            else:
                v4_p = dict(parameters["v4_prompt"])
                caption = dict(v4_p.get("caption") or {})
                caption["base_caption"] = request.prompt
                v4_p["caption"] = caption
                parameters["v4_prompt"] = v4_p

            if "v4_negative_prompt" not in parameters or not isinstance(parameters.get("v4_negative_prompt"), dict):
                parameters["v4_negative_prompt"] = {
                    "caption": {"base_caption": negative, "char_captions": []},
                    "use_coords": False,
                    "use_order": False,
                }
            else:
                v4_np = dict(parameters["v4_negative_prompt"])
                caption = dict(v4_np.get("caption") or {})
                caption["base_caption"] = negative
                v4_np["caption"] = caption
                parameters["v4_negative_prompt"] = v4_np

        parameters["uc"] = negative
        parameters["negative_prompt"] = negative

        return parameters
