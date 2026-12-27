from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Mapping

from tags_machine_core.backends import backend_support_report
from tags_machine_core.composers import AgentCompositionRequired
from tags_machine_core.composers.cache import PromptCache
from tags_machine_core.contracts import GenerationResult, PromptBundle, RenderRequest
from tags_machine_core.json_tools import to_jsonable
from tags_machine_core.nodes import NodeReader, ResolvedNode, ResolvedNodeSet
from tags_machine_core.nodes.clothing_overlay import apply_clothing_overlay
from tags_machine_core.nodes.models import NodeDocument
from tags_machine_core.nodes.resolved import node_role_order
from tags_machine_core.novelai_seeds import novelai_seed
from tags_machine_core.services.generation_service import GenerationService
from tags_machine_core.services.json_api_models import (
    AgentComposeResolution,
    BatchItemRequest,
    BatchItemResult,
    ComposeRenderPlanResolution,
    ComposeRenderPlanResult,
)

GenerationExecutor = Callable[[RenderRequest, Mapping[str, Any]], GenerationResult | Mapping[str, Any]]
ArtistLoader = Callable[[str], NodeDocument]


class GenerationJsonApi:
    """面向前端、worker 和 CLI 的轻量 JSON 边界，不负责 HTTP 传输。"""

    def __init__(
        self,
        *,
        service: GenerationService | None = None,
        node_reader: NodeReader | None = None,
        generation_executor: GenerationExecutor | None = None,
        artist_loader: ArtistLoader | None = None,
    ):
        self.service = service or GenerationService()
        self.node_reader = node_reader or NodeReader()
        self.generation_executor = generation_executor
        self.artist_loader = artist_loader

    def backend_support(self, request: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if request is not None:
            _mapping(request, "backend-support request")
        return backend_support_report()

    def compose(self, request: Mapping[str, Any]) -> dict[str, Any]:
        data = _mapping(request, "compose request")
        if _is_agent_compose_request(data):
            return self.compose_agent(data)

        # `prompt` 表示调用方已经提供完整角色 + 动作提示词；即使同时带节点，
        # 节点也只作为后续 renderer 的上下文，不在 compose 层二次拼接。
        if "prompt" in data:
            bundle = self.service.compose_full_prompt(
                prompt=str(data.get("prompt") or ""),
                negative=str(data.get("negative") or ""),
                prompt_policy=_optional_mapping(data.get("prompt_policy")),
            )
            return to_jsonable(bundle)

        resolved_nodes = self._load_resolved_nodes(data)
        if not resolved_nodes and "prompt" not in data:
            raise ValueError("compose request must provide prompt or at least one node")

        bundle = self.service.compose_resolved_nodes(
            resolved_nodes,
            extra_prompt=str(data.get("extra_prompt") or data.get("prompt") or ""),
            negative=str(data.get("negative") or ""),
            character_scope=_optional_string(data.get("character_scope")),
            body_scope=_optional_string(data.get("body_scope")),
            identity_minimal_sections=_optional_non_empty_string_list(
                data.get("identity_minimal_sections"),
                label="identity_minimal_sections",
            ),
            prompt_policy=_optional_mapping(data.get("prompt_policy")),
        )
        return to_jsonable(bundle)

    def agent_task(self, request: Mapping[str, Any]) -> dict[str, Any]:
        data = _mapping(request, "agent-task request")
        resolved_nodes = self._load_agent_resolved_inputs(data)
        task = self.service.build_agent_composition_task_resolved_nodes(
            resolved_nodes,
            extra_prompt=str(data.get("extra_prompt") or data.get("prompt") or ""),
            negative=str(data.get("negative") or ""),
            character_scope=_optional_string(data.get("character_scope") or data.get("body_scope")),
            instructions=_string_list(_agent_value(data, "instructions", "instruction")),
            agent_model=_agent_model_value(data),
        )
        return to_jsonable(task)

    def compose_agent(self, request: Mapping[str, Any]) -> dict[str, Any]:
        data = _mapping(request, "compose-agent request")
        resolved_nodes = self._load_agent_resolved_inputs(data)
        result = _optional_mapping(_agent_value(data, "agent_result", "result"))
        task_negative = str(data.get("negative") or "")
        prompt = _optional_string(data.get("prompt"))
        if prompt and result is None:
            result = {
                "positive": prompt,
                "negative": task_negative,
                "character_scope": _optional_string(data.get("character_scope") or data.get("body_scope")),
            }
            task_negative = ""
        cache_dir = _optional_string(_agent_value(data, "cache_dir", "cache_root"))
        cache = PromptCache(cache_dir) if cache_dir else None
        bundle = self.service.compose_resolved_nodes_with_agent(
            resolved_nodes,
            extra_prompt=str(data.get("extra_prompt") or ""),
            negative=task_negative,
            character_scope=_optional_string(data.get("character_scope") or data.get("body_scope")),
            instructions=_string_list(_agent_value(data, "instructions", "instruction")),
            agent_model=_agent_model_value(data),
            result=result,
            cache=cache,
        )
        contract = _optional_mapping(data.get("contract"))
        if contract is not None:
            bundle = bundle.model_copy(
                update={
                    "meta": bundle.meta.model_copy(
                        update={"extra": {**bundle.meta.extra, "contract": _contract_trace(contract)}}
                    )
                }
            )
        return to_jsonable(bundle)

    def resolve_agent(self, request: Mapping[str, Any]) -> dict[str, Any]:
        data = _mapping(request, "resolve-agent request")
        try:
            bundle = self.compose_agent(data)
        except AgentCompositionRequired as exc:
            return _response_model_to_jsonable(
                AgentComposeResolution(
                    status="requires_agent",
                    agent_task=exc.task,
                )
            )
        return _response_model_to_jsonable(
            AgentComposeResolution(
                status="ready",
                prompt_bundle=PromptBundle.model_validate(bundle),
            )
        )

    def render_plan(self, request: Mapping[str, Any]) -> dict[str, Any]:
        data = _mapping(request, "render-plan request")
        bundle_data = data.get("prompt_bundle") or data.get("bundle")
        if bundle_data is None:
            raise ValueError("render-plan request must include prompt_bundle")
        bundle = PromptBundle.model_validate(bundle_data)
        backend = str(data.get("backend") or "novelai")
        artist = self._load_optional_artist_node(data.get("artist") or data.get("artist_node"))
        resolved_nodes = self._load_resolved_nodes(data)
        request_model = self.service.build_render_request(
            bundle,
            backend=backend,
            seed=_render_seed(data.get("seed"), backend),
            artist=artist,
            resolved_nodes=resolved_nodes,
            width=_int_or_default(data.get("width"), 1024),
            height=_int_or_default(data.get("height"), 1024),
            model=_optional_string(data.get("model")),
            action=str(data.get("action") or _default_render_action(backend)),
            params=dict(_optional_mapping(data.get("params")) or {}),
            prompt_policy=_optional_mapping(data.get("prompt_policy")),
            policy_target=_render_policy_target(bundle, data),
        )
        return to_jsonable(request_model)

    def compose_render_plan(self, request: Mapping[str, Any]) -> dict[str, Any]:
        data = _mapping(request, "compose-render-plan request")
        compose_request = _mapping(data.get("compose") or data, "compose request")
        render_request = dict(_mapping(data.get("render") or {}, "render request"))
        if "artist" not in render_request and "artist_node" not in render_request:
            if "artist" in compose_request:
                render_request["artist"] = compose_request["artist"]
            elif "artist_node" in compose_request:
                render_request["artist_node"] = compose_request["artist_node"]
        bundle = self.compose(compose_request)
        render_request["prompt_bundle"] = bundle
        if "prompt_policy" not in render_request and "prompt_policy" in compose_request:
            render_request["prompt_policy"] = compose_request["prompt_policy"]
        if "policy_target" not in render_request:
            render_request["policy_target"] = _compose_policy_target(compose_request)
        self._copy_render_context_nodes(compose_request, render_request)
        result = ComposeRenderPlanResult(
            prompt_bundle=PromptBundle.model_validate(bundle),
            render_request=RenderRequest.model_validate(self.render_plan(render_request)),
        )
        return _response_model_to_jsonable(result)

    def resolve_compose_render_plan(self, request: Mapping[str, Any]) -> dict[str, Any]:
        try:
            result = self.compose_render_plan(request)
        except AgentCompositionRequired as exc:
            return _response_model_to_jsonable(
                ComposeRenderPlanResolution(
                    status="requires_agent",
                    agent_task=exc.task,
                )
            )
        return _response_model_to_jsonable(
            ComposeRenderPlanResolution(
                status="ready",
                prompt_bundle=PromptBundle.model_validate(result["prompt_bundle"]),
                render_request=RenderRequest.model_validate(result["render_request"]),
            )
        )

    def resolve_batch_item(self, request: Mapping[str, Any]) -> dict[str, Any]:
        item = BatchItemRequest.model_validate(_mapping(request, "batch item request"))
        resolution = self.resolve_compose_render_plan(
            {
                "compose": item.compose,
                "render": item.render,
            }
        )
        if resolution["status"] == "requires_agent":
            return _response_model_to_jsonable(
                BatchItemResult(
                    id=item.id,
                    status="requires_agent",
                    output=item.output,
                    agent_task=resolution["agent_task"],
                )
            )
        return _response_model_to_jsonable(
            BatchItemResult(
                id=item.id,
                status="ready",
                output=item.output,
                prompt_bundle=PromptBundle.model_validate(resolution["prompt_bundle"]),
                render_request=RenderRequest.model_validate(resolution["render_request"]),
            )
        )

    def generate(self, request: Mapping[str, Any]) -> dict[str, Any]:
        data = _mapping(request, "generate request")
        request_data = data.get("render_request") or data.get("request")
        if request_data is None:
            raise ValueError("generate request must include render_request")
        render_request = RenderRequest.model_validate(request_data)
        if self.generation_executor is None:
            raise ValueError("generate request requires a generation_executor")
        result = self.generation_executor(render_request, data)
        if isinstance(result, GenerationResult):
            return to_jsonable(result)
        return to_jsonable(GenerationResult.model_validate(result))

    def _load_optional_node(self, value: Any) -> NodeDocument | None:
        if value is None or value == "":
            return None
        if isinstance(value, NodeDocument):
            return value
        if isinstance(value, (str, Path)):
            return self.node_reader.read(value)
        if isinstance(value, Mapping):
            return NodeDocument.model_validate(value)
        raise ValueError(f"Expected node path or node mapping, got: {type(value).__name__}")

    def _load_optional_artist_node(self, value: Any) -> NodeDocument | None:
        if value is None or value == "":
            return None
        if self.artist_loader is not None and isinstance(value, (str, Path)):
            return self.artist_loader(str(value))
        return self._load_optional_node(value)

    def _load_resolved_nodes(self, data: Mapping[str, Any]) -> ResolvedNodeSet:
        items: list[tuple[str, str, NodeDocument]] = []
        nodes_value = data.get("nodes")
        if isinstance(nodes_value, list):
            for raw_item in nodes_value:
                item = _mapping(raw_item, "node list item")
                role = str(item.get("role") or "").strip()
                ref = str(item.get("ref") or item.get("path") or "").strip()
                if not role or not ref:
                    raise ValueError("node list items require role and ref")
                node = self._load_node_for_role(role, item.get("node") or ref)
                if node is None:
                    raise ValueError("node list item resolved to empty node")
                if role == "character":
                    clothing_value = item.get("clothing") or item.get("clothing_ref")
                    if clothing_value:
                        clothing_node = self._load_optional_node(clothing_value)
                        if clothing_node:
                            node = apply_clothing_overlay(node, clothing_node)
                items.append((role, ref, node))
        else:
            nodes = _mapping(nodes_value or {}, "compose request nodes")
            for role in ("character", "action", "background", "artist"):
                value = nodes.get(role) or data.get(role)
                for ref, node in self._load_node_values(value, role=role):
                    items.append((role, ref, node))

        items.sort(key=lambda item: node_role_order(item[0]))
        role_counts: dict[str, int] = {}
        resolved: list[ResolvedNode] = []
        for role, ref, node in items:
            index = role_counts.get(role, 0)
            role_counts[role] = index + 1
            resolved.append(ResolvedNode(role=role, ref=ref, index=index, node=node))
        return ResolvedNodeSet(resolved)

    def _load_node_for_role(self, role: str, value: Any) -> NodeDocument | None:
        if role == "artist":
            return self._load_optional_artist_node(value)
        return self._load_optional_node(value)

    def _load_node_values(self, value: Any, *, role: str) -> list[tuple[str, NodeDocument]]:
        if value is None or value == "":
            return []
        if isinstance(value, list):
            items: list[tuple[str, NodeDocument]] = []
            for item in value:
                items.extend(self._load_node_values(item, role=role))
            return items
        if isinstance(value, Mapping) and ("ref" in value or "path" in value or "node" in value):
            ref = str(value.get("ref") or value.get("path") or "").strip()
            node = self._load_node_for_role(role, value.get("node") or ref or value)
            if node is None:
                return []
            return [(ref or node.source_ref(), node)]
        node = self._load_node_for_role(role, value)
        if node is None:
            return []
        return [(str(value), node)]

    def _load_agent_resolved_inputs(
        self,
        data: Mapping[str, Any],
    ) -> ResolvedNodeSet:
        resolved_nodes = self._load_resolved_nodes(data)
        if not [item for item in resolved_nodes if item.role != "artist"]:
            raise ValueError("agent request must provide at least one non-artist node")
        return resolved_nodes

    def _copy_render_context_nodes(
        self,
        compose_request: Mapping[str, Any],
        render_request: dict[str, Any],
    ) -> None:
        if "nodes" not in render_request and "nodes" in compose_request:
            render_request["nodes"] = compose_request["nodes"]
        for key in ("character", "action", "background", "artist"):
            if key not in render_request and key in compose_request:
                render_request[key] = compose_request[key]


def _contract_trace(value: Mapping[str, Any]) -> dict[str, Any]:
    """保存契约来源和生成时的原始提示词块，供结果图回退。"""
    trace: dict[str, Any] = {}
    for key in ("id", "frame_id", "prompt_hash", "artist"):
        item = value.get(key)
        if item is not None and str(item).strip():
            trace[key] = str(item).strip()[:300]
    if "id" not in trace or "frame_id" not in trace:
        raise ValueError("contract trace requires id and frame_id")
    if "prompts" in value:
        from tags_machine_core.compose_contracts.parser import PROMPT_INFO_RE

        prompts = value["prompts"]
        if not isinstance(prompts, dict) or not all(
            isinstance(key, str) and PROMPT_INFO_RE.fullmatch(key) and isinstance(text, str)
            for key, text in prompts.items()
        ):
            raise ValueError("invalid contract prompt blocks")
        trace["prompts"] = prompts
    return trace


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    raise ValueError(f"Expected mapping for {label}")


def _response_model_to_jsonable(value: Any) -> dict[str, Any]:
    data = to_jsonable(value)
    if not isinstance(data, dict):
        raise ValueError("JSON API response model must serialize to an object")
    # 状态响应保持旧契约：未使用的顶层分支直接省略，而不是输出 null。
    return {key: item for key, item in data.items() if item is not None}


def _optional_mapping(value: Any) -> Mapping[str, Any] | None:
    if value is None:
        return None
    return _mapping(value, "optional mapping")


def _optional_string(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _string_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item).strip()]
    raise ValueError(f"Expected string or list of strings, got: {type(value).__name__}")


def _optional_non_empty_string_list(value: Any, *, label: str) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be a non-empty list of strings")
    result: list[str] = []
    for item in value:
        text = str(item).strip()
        if not text:
            raise ValueError(f"{label} must not contain empty values")
        if text not in result:
            result.append(text)
    if not result:
        raise ValueError(f"{label} must contain at least one section")
    return result


def _render_seed(value: Any, backend: str) -> int | None:
    if value is None or value == "":
        return None
    return novelai_seed(value) if backend == "novelai" else int(value)


def _int_or_default(value: Any, default: int) -> int:
    return default if value is None or value == "" else int(value)


def _default_render_action(backend: str) -> str:
    return "generate" if backend == "novelai" else "render-plan"


def _compose_policy_target(data: Mapping[str, Any]) -> str:
    if _is_agent_compose_request(data):
        return "agent"
    if "prompt" in data and not data.get("nodes"):
        return "full_prompt"
    return "script"


def _render_policy_target(bundle: PromptBundle, data: Mapping[str, Any]) -> str:
    explicit = _optional_string(data.get("policy_target"))
    if explicit in {"script", "agent", "full_prompt"}:
        return explicit
    if bundle.meta.composer_type == "agent":
        return "agent"
    return "script"


def _is_agent_compose_request(data: Mapping[str, Any]) -> bool:
    composer = _optional_string(data.get("composer") or data.get("composer_type"))
    if composer == "agent":
        return True
    return "agent_result" in data or "agent" in data


def _agent_value(data: Mapping[str, Any], *keys: str) -> Any:
    agent = data.get("agent")
    agent_data = agent if isinstance(agent, Mapping) else {}
    for key in keys:
        if key in data:
            return data[key]
        if key in agent_data:
            return agent_data[key]
    cache = data.get("cache")
    cache_data = cache if isinstance(cache, Mapping) else {}
    for key in keys:
        if key in cache_data:
            return cache_data[key]
    return None


def _agent_model_value(data: Mapping[str, Any]) -> str | None:
    value = data.get("agent_model")
    if value is not None:
        return _optional_string(value)
    agent = data.get("agent")
    agent_data = agent if isinstance(agent, Mapping) else {}
    return _optional_string(
        agent_data.get("agent_model")
        or agent_data.get("model")
        or agent_data.get("model_version")
    )
