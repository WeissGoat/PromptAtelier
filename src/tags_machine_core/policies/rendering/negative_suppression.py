"""按正向条件过滤画风正向和负面标签。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from tags_machine_core.policies.config import PolicyTarget, PromptPolicyConfig
from tags_machine_core.policies.tokens import canonicalize_tag


class NegativeSuppressionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=1)
    artist_ref: str | None = Field(default=None, min_length=1)
    remove_artist_positive: list[str] = Field(default_factory=list)
    default_negative: list[str] = Field(default_factory=list)
    when_any: list[str] = Field(default_factory=list)
    when_all: list[str] = Field(default_factory=list)
    unless_any: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)

    @field_validator(
        "when_any", "when_all", "unless_any", "remove", "remove_artist_positive", "default_negative"
    )
    @classmethod
    def normalize_tags(cls, tags: list[str]) -> list[str]:
        keys = list(dict.fromkeys(canonicalize_tag(tag) for tag in tags))
        if "" in keys:
            raise ValueError("negative_suppression tags must not be empty")
        return keys

    @model_validator(mode="after")
    def check_trigger(self) -> NegativeSuppressionSpec:
        if not self.when_any and not self.when_all:
            raise ValueError("negative_suppression requires when_any or when_all")
        if not self.remove and not self.remove_artist_positive:
            raise ValueError("negative_suppression requires remove or remove_artist_positive")
        if not set(self.default_negative).issubset(self.remove):
            raise ValueError("default_negative must be a subset of remove")
        return self

    def matches(self, positive: set[str]) -> bool:
        return (
            (not self.when_any or not positive.isdisjoint(self.when_any))
            and positive.issuperset(self.when_all)
            and positive.isdisjoint(self.unless_any)
        )


class NegativeSuppressionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: list[NegativeSuppressionSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_ids(self) -> NegativeSuppressionOptions:
        if len({rule.id for rule in self.rules}) != len(self.rules):
            raise ValueError("duplicate negative_suppression rule id")
        return self


class NegativeSuppressionRule:
    id = "negative_suppression"
    version = "v1"
    # 此时还没有 RenderRequest，不能放进修改最终请求的 renderer 队列。
    scope = "renderer_prompt"
    phase = "bundle_finalize"
    default_enabled = False
    options_model = NegativeSuppressionOptions

    @classmethod
    def active_rules(
        cls, policy: PromptPolicyConfig | None, target: PolicyTarget, artist_ref: str = ""
    ) -> list[NegativeSuppressionSpec]:
        if not policy or not policy.target_enabled(target) or not policy.rule_enabled(cls.id):
            return []
        rules = cls.options_model.model_validate(policy.options_for(cls.id)).rules
        artist_name = artist_ref.replace("\\", "/").rstrip("/").split("/")[-1]
        return [rule for rule in rules if rule.artist_ref in (None, artist_name, artist_ref)]

    @staticmethod
    def apply(positive: set[str], rules: list[NegativeSuppressionSpec]) -> dict[str, str]:
        # 同名消除优先，重复目标只归因于第一条命中的规则。
        removals: dict[str, str] = {}
        for rule in rules:
            if rule.matches(positive):
                for key in rule.remove:
                    if key not in positive:
                        removals.setdefault(key, rule.id)
        return removals
