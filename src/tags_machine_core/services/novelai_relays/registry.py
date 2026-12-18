from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator
import yaml

from tags_machine_core.clients.novelai import IMAGE_BASE_URL

from . import tenshimomone, tiaoshu

if TYPE_CHECKING:
    from ..novelai_usage import NovelAIUsageInfo


# YAML 只能引用已注册的解析器，不加载任意模块。未指定时沿用标准订阅字段。
USAGE_ADAPTERS = {
    "tenshimomone": tenshimomone.apply_usage,
    "tiaoshu": tiaoshu.apply_usage,
}


class Relay(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    name: str = Field(min_length=1)
    base_url: HttpUrl
    token_prefix: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9_-]+$")
    usage_adapter: str | None = None
    help_url: HttpUrl | None = None
    draw_url: HttpUrl | None = None
    rpm_limit: int | None = Field(default=None, ge=1)
    rpm_window_seconds: float = Field(default=61.0, gt=0.0)

    @field_validator("base_url", "help_url", "draw_url")
    @classmethod
    def validate_public_url(cls, url: HttpUrl | None) -> HttpUrl | None:
        if url and (url.username or url.password):
            raise ValueError("公开线路地址不能包含凭据")
        return url

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, url: HttpUrl) -> HttpUrl:
        if url.query or url.fragment:
            raise ValueError("接口根地址不能包含查询参数或片段")
        return url

    @field_validator("usage_adapter")
    @classmethod
    def validate_adapter(cls, name: str | None) -> str | None:
        if name is not None and name not in USAGE_ADAPTERS:
            raise ValueError(f"未注册的订阅解析器 {name}")
        return name

    @property
    def endpoint(self) -> str:
        return str(self.base_url).rstrip("/")

    def preset(self) -> dict[str, str]:
        return {
            "label": self.name,
            "base_url": self.endpoint,
            **self.model_dump(
                mode="json", include={"token_prefix", "help_url", "draw_url"}, exclude_none=True,
            ),
        }


class RelayRegistry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relays: dict[str, Relay]

    @model_validator(mode="after")
    def validate_unique_routes(self) -> RelayRegistry:
        urls = {IMAGE_BASE_URL}
        prefixes = ["pst-"]
        for key, relay in self.relays.items():
            prefix = relay.token_prefix
            if any(prefix.startswith(p) or p.startswith(prefix) for p in prefixes):
                raise ValueError(f"{key} 的密钥前缀与其他线路冲突")
            if relay.endpoint in urls:
                raise ValueError(f"{key} 的接口地址与其他线路重复")
            urls.add(relay.endpoint)
            prefixes.append(prefix)
        return self

    def for_token(self, token: str) -> Relay | None:
        return next((r for r in self.relays.values() if token.startswith(r.token_prefix)), None)

    def for_url(self, base_url: str) -> Relay | None:
        url = base_url.strip().rstrip("/")
        return next((r for r in self.relays.values() if r.endpoint == url), None)

    def apply_usage(self, info: NovelAIUsageInfo, data: dict[str, Any]) -> None:
        """按实际请求地址选择解析器，手动指定的自建站不继承同前缀服务商的规则。"""
        relay = self.for_url(info.base_url)
        if relay and relay.usage_adapter:
            USAGE_ADAPTERS[relay.usage_adapter](info, data)

    def presets(self) -> list[dict[str, str]]:
        return [
            {"label": "NovelAI 官方", "base_url": IMAGE_BASE_URL, "token_prefix": "pst-"},
            *(relay.preset() for relay in self.relays.values()),
        ]


@cache
def get_registry() -> RelayRegistry:
    # 源码运行时读取仓库配置，安装 wheel 时使用同一份随包发布的文件。
    path = Path(__file__).with_name("novelai_relays.yaml")
    if not path.is_file():
        path = Path(__file__).resolve().parents[4] / "configs" / path.name
    return RelayRegistry.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
