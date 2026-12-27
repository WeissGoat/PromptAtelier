from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml

from tags_machine_core.backends import (
    RENDER_BACKENDS,
    backend_support_report,
    ensure_backend_can_execute,
)
from tags_machine_core.comfyui_preflight import preflight_render_request, run_comfyui_preflight
from tags_machine_core.composers import AgentCompositionRequired, load_agent_result
from tags_machine_core.composers.cache import PromptCache
from tags_machine_core.config import COMFYUI_TARGET_ENV, build_prompt_policy_provider, load_config
from tags_machine_core.contracts import GenerationResult, RenderRequest
from tags_machine_core.execution import execute_render_request as _execute_render_request
from tags_machine_core.json_tools import sanitize_json_for_display
from tags_machine_core.knowledge_base.cli import add_knowledge_base_subparser
from tags_machine_core.compose_contracts.cli import add_contract_subparser
from tags_machine_core.logging_config import configure_logging, get_logger
from tags_machine_core.nodes import (
    ArtistInputFilter,
    NodeInput,
    NodeReader,
    NovelAIArtistRepository,
    ResolvedNode,
    ResolvedNodeSet,
    validate_node_tree,
)
from tags_machine_core.nodes.novelai_artist import is_legacy_artist_dir
from tags_machine_core.nodes.resolved import node_role_order
from tags_machine_core.services import GenerationJsonApi, GenerationService
from tags_machine_core.tools.action_resolver.cli import add_action_resolver_subparser
from tags_machine_core.tools.task_tools.cli import add_task_tools_subparser
from tags_machine_core.verification import (
    archive_acceptance_case,
    build_image_comparison_report,
    build_acceptance_record,
    build_prompt_policy_acceptance_report,
    compare_render_parameters,
    load_render_parameter_source,
    normalize_render_parameters,
    parse_intentional_difference_args,
    parse_whitelist_args,
    read_image_parameters,
    run_core_verification,
    verify_acceptance_record,
    verify_acceptance_suite,
)
from tags_machine_core.batch import (
    BatchPlanner,
    BatchRunner,
    BatchSpec,
    latest_manifest_entries,
    load_batch_spec,
    load_batch_spec_mapping,
    write_initial_manifest,
)
from tags_machine_core.batch.paths import resolve_batch_output_path


logger = get_logger(__name__)


def _agent_instructions(args) -> list[str]:
    return (getattr(args, "agent_instruction", None) or []) + (
        getattr(args, "instruction", None) or []
    )


def print_json(value, *, full: bool = False) -> None:
    data = sanitize_json_for_display(value, full=full)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        print(text)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(text.encode("utf-8"))
        sys.stdout.buffer.write(b"\n")


def _load_command_config(path: str | Path, args=None):
    config = load_config(Path(path))
    if args is None or not getattr(args, "log_level", None):
        configure_logging(config.logging.level)
    comfyui_target = getattr(args, "comfyui_target", None) if args is not None else None
    if comfyui_target:
        config = config.model_copy(
            update={"comfyui": config.comfyui.with_default_target(comfyui_target)}
        )
    logger.trace("loaded config path=%s logging.level=%s", path, config.logging.level)
    return config


def _policy_provider_from_config(path: str | Path, args=None):
    config = _load_command_config(path, args)
    return build_prompt_policy_provider(config, config_path=path)


def cmd_compose(args) -> int:
    service = _generation_service_for_args(args)
    bundle = _build_bundle(service, args)
    print_json(bundle, full=args.full)
    return 0


def cmd_compose_nodes(args) -> int:
    service = _generation_service_for_args(args)
    bundle = _build_bundle_from_nodes(service, args)
    print_json(bundle, full=args.full)
    return 0


def cmd_agent_task_nodes(args) -> int:
    service = GenerationService()
    resolved_nodes = _read_resolved_nodes(args)
    task = service.build_agent_composition_task_resolved_nodes(
        resolved_nodes,
        extra_prompt=args.extra_prompt or "",
        negative=args.negative or "",
        character_scope=args.character_scope or args.body_scope,
        instructions=_agent_instructions(args),
        agent_model=args.agent_model,
    )
    print_json(task, full=args.full)
    return 0


def cmd_compose_agent_nodes(args) -> int:
    service = GenerationService()
    resolved_nodes = _read_resolved_nodes(args)
    cache = PromptCache(args.cache_dir) if args.cache_dir else None
    result = load_agent_result(args.agent_result) if args.agent_result else None
    bundle = service.compose_resolved_nodes_with_agent(
        resolved_nodes,
        extra_prompt=args.extra_prompt or "",
        negative=args.negative or "",
        character_scope=args.character_scope or args.body_scope,
        instructions=_agent_instructions(args),
        agent_model=args.agent_model,
        result=result,
        cache=cache,
    )
    print_json(bundle, full=args.full)
    return 0


def cmd_render_plan(args) -> int:
    service = _generation_service_for_args(args)
    artist_ref, artist = _load_render_artist(args)
    bundle = _build_bundle(service, args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    request = service.build_render_request(
        bundle,
        backend=args.backend,
        seed=args.seed,
        artist=artist,
        resolved_nodes=resolved_nodes,
        width=args.width,
        height=args.height,
        model=args.model,
        action=_render_action(args.backend),
        params=_load_json_arg(args.params_json),
        prompt_policy=_prompt_policy_from_args(args, target="full_prompt"),
        policy_target="full_prompt",
    )
    print_json(request, full=args.full)
    return 0


def cmd_render_plan_nodes(args) -> int:
    service = _generation_service_for_args(args)
    artist_ref, artist = _load_render_artist(args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    bundle = service.compose_resolved_nodes(
        resolved_nodes,
        extra_prompt=args.extra_prompt or "",
        negative=args.negative or "",
        character_scope=args.character_scope or args.body_scope,
    )
    request = service.build_render_request(
        bundle,
        backend=args.backend,
        seed=args.seed,
        artist=artist,
        resolved_nodes=resolved_nodes,
        width=args.width,
        height=args.height,
        model=args.model,
        action=_render_action(args.backend),
        params=_load_json_arg(args.params_json),
        prompt_policy=_prompt_policy_from_args(args, target="script"),
        policy_target="script",
    )
    print_json(request, full=args.full)
    return 0


def cmd_run_prompt(args) -> int:
    service = _generation_service_for_args(args)
    logger.info(
        "run-prompt start backend=%s composer=%s dry_run=%s artist=%s model=%s nt=%s",
        getattr(args, "backend", "novelai"),
        getattr(args, "composer", "full"),
        args.dry_run,
        getattr(args, "artist", None) or getattr(args, "artist_node", None),
        args.model,
        args.nt,
    )
    try:
        bundle, request = _build_prompt_artifacts(service, args)
    except AgentCompositionRequired as exc:
        result = {
            "schema": "tags-machine-core.run-prompt-result/v1",
            "status": "requires_agent",
            "dry_run": True,
            "agent_task": exc.task,
        }
        print_json(result, full=args.full)
        return 0
    result: dict[str, Any] = {
        "schema": "tags-machine-core.run-prompt-result/v1",
        "status": "ready",
        "dry_run": args.dry_run,
        "prompt_bundle": bundle,
        "render_request": request,
    }
    if not args.dry_run:
        if not args.config:
            raise ValueError("run-prompt without --dry-run requires --config")
        config = _load_command_config(args.config, args)
        result["generation_result"] = _execute_render_request(
            config,
            request,
            output_dir=args.output_dir,
            image_format=args.format,
            allow_experimental_backend=False,
        )
        images = result["generation_result"].images
        logger.info(
            "run-prompt generation complete image_count=%s paths=%s",
            len(images),
            [str(image.path) for image in images],
        )
    print_json(result, full=args.full)
    return 0


def cmd_run_action(args) -> int:
    service = _generation_service_for_args(args)
    logger.info(
        "run-action start backend=%s dry_run=%s artist=%s model=%s nt=%s",
        getattr(args, "backend", "novelai"),
        args.dry_run,
        getattr(args, "artist", None) or getattr(args, "artist_node", None),
        args.model,
        args.nt,
    )
    bundle, request = _build_action_artifacts(service, args)
    result: dict[str, Any] = {
        "schema": "tags-machine-core.run-action-result/v1",
        "status": "ready",
        "dry_run": args.dry_run,
        "prompt_bundle": bundle,
        "render_request": request,
    }
    if not args.dry_run:
        if not args.config:
            raise ValueError("run-action without --dry-run requires --config")
        config = _load_command_config(args.config, args)
        result["generation_result"] = _execute_render_request(
            config,
            request,
            output_dir=args.output_dir,
            image_format=args.format,
            allow_experimental_backend=False,
        )
    print_json(result, full=args.full)
    return 0


def cmd_generate(args) -> int:
    config = _load_command_config(args.config, args)
    service = _generation_service_for_args(args, config=config)
    artist_ref, artist = _load_render_artist(args)
    bundle = _build_bundle(service, args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    request = service.build_novelai_request(
        bundle,
        seed=args.seed,
        artist=artist,
        resolved_nodes=resolved_nodes,
        width=args.width,
        height=args.height,
        model=args.model,
        params=_load_json_arg(args.params_json),
        prompt_policy=_prompt_policy_from_args(args, target="full_prompt"),
        policy_target="full_prompt",
    )
    result = _execute_render_request(
        config,
        request,
        output_dir=args.output_dir,
        image_format=config.defaults.image_format,
        allow_experimental_backend=False,
    )
    print_json(result, full=args.full)
    return 0


def cmd_execute_render_request(args) -> int:
    config = _load_command_config(args.config, args)
    request = _load_render_request(args.request)
    result = _execute_render_request(
        config,
        request,
        output_dir=args.output_dir,
        image_format=config.defaults.image_format,
        allow_experimental_backend=args.allow_experimental_backend,
        client_id=args.client_id,
        comfyui_no_wait=args.comfyui_no_wait,
        comfyui_poll_interval=args.comfyui_poll_interval,
        comfyui_max_wait_seconds=args.comfyui_max_wait_seconds,
    )
    print_json(result, full=args.full)
    return 0


def cmd_comfyui_check(args) -> int:
    target = None
    if args.config:
        target = _load_command_config(args.config, args).comfyui.resolve_target()
    elif args.live or args.comfyui_target:
        raise ValueError("comfyui-check --live/--comfyui-target requires --config")
    report = run_comfyui_preflight(
        preflight_render_request(
            artist_node=args.artist_node,
            workflow=args.workflow,
            output_nodes=args.output_nodes,
        ),
        target=target,
        manifest_path=args.manifest,
        live=args.live,
        prune=not args.no_prune,
        path_style=args.path_style,
    )
    print_json(report, full=args.full)
    return 0 if report["ok"] else 1


def cmd_novelai_usage(args) -> int:
    from tags_machine_core.services.novelai_usage import (
        format_usage_summary,
        inquire_novelai_usage,
    )

    token = getattr(args, "token", None) or os.environ.get("NAI_ACCESS_TOKEN")
    base_url: str | None = os.environ.get("NAI_BASE_URL") or None
    if getattr(args, "config", None):
        try:
            cfg = load_config(Path(args.config))
            if not token:
                token = cfg.novelai.access_token or (
                    os.environ.get(cfg.novelai.access_token_env) if cfg.novelai.access_token_env else None
                )
            if not base_url and cfg.novelai.base_url:
                base_url = cfg.novelai.base_url
        except Exception:
            pass
    if not token or not base_url:
        for candidate in (Path("configs/server.yaml"), Path("configs/local.yaml")):
            if not candidate.is_file():
                continue
            try:
                cfg = load_config(candidate)
                if not token:
                    token = cfg.novelai.access_token or (
                        os.environ.get(cfg.novelai.access_token_env) if cfg.novelai.access_token_env else None
                    )
                if not base_url and cfg.novelai.base_url:
                    base_url = cfg.novelai.base_url
                if token and base_url:
                    break
            except Exception:
                pass

    info = inquire_novelai_usage(token, base_url=base_url or "https://image.novelai.net")
    if getattr(args, "json", False):
        print(json.dumps(info.model_dump(), ensure_ascii=False, indent=2))
    else:
        print(format_usage_summary(info))
    return 0 if (info.configured and not info.error) else 1


def cmd_inspect_artist(args) -> int:
    config = _load_command_config(args.config, args)
    artist = NovelAIArtistRepository(config.legacy.design_root).load_node(args.artist)
    print_json(artist, full=args.full)
    return 0


def cmd_inspect_node(args) -> int:
    node = NodeReader().read(args.path)
    print_json(node, full=args.full)
    return 0


def cmd_validate_node_tree(args) -> int:
    result = validate_node_tree(args.path)
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0 if result["valid"] else 2


def cmd_config(args) -> int:
    config = _load_command_config(args.path, args)
    print_json(config, full=args.full)
    return 0


def cmd_backend_support(args) -> int:
    print_json(backend_support_report(), full=args.full)
    return 0


def cmd_inspect_image_params(args) -> int:
    params = read_image_parameters(args.path)
    if args.normalized:
        params = normalize_render_parameters(params)
    print_json(params, full=args.full)
    return 0


def cmd_compare_render_params(args) -> int:
    left = load_render_parameter_source(args.left)
    right = load_render_parameter_source(args.right)
    diffs = compare_render_parameters(left, right)
    result = {
        "match": not diffs,
        "diff_count": len(diffs),
        "diffs": [diff.as_dict() for diff in diffs],
    }
    if args.show_normalized:
        result["left_normalized"] = normalize_render_parameters(left)
        result["right_normalized"] = normalize_render_parameters(right)
    print_json(result, full=args.full)
    return 0 if not diffs else 2


def cmd_compare_image_result(args) -> int:
    report = build_image_comparison_report(
        args.legacy_image,
        args.core_generation_result,
        core_image=args.core_image,
        visual_result=args.visual_result,
        visual_notes=args.visual_note or [],
    )
    if args.output:
        _write_structured_output(report, Path(args.output), output_format=args.format)
    print_json(report, full=args.full)
    return 0 if report["match"] else 2


def cmd_verify_prompt_policy_acceptance(args) -> int:
    report = build_prompt_policy_acceptance_report(
        legacy_image=args.legacy_image,
        core_run_result=args.core_run_result,
        core_generation_result=args.core_generation_result,
        prompt_bundle=args.prompt_bundle,
        core_image=args.core_image,
        visual_result=args.visual_result,
        visual_notes=args.visual_note or [],
        whitelist=parse_whitelist_args(args.whitelist),
        intentional_differences=parse_intentional_difference_args(args.intentional_difference),
        expected_profile=args.expected_profile,
        required_rules=args.require_policy_rule or [],
        expect_tokens=args.expect_token or [],
        reject_tokens=args.reject_token or [],
    )
    if args.output:
        _write_structured_output(report, Path(args.output), output_format=args.format)
    print_json(report, full=args.full)
    return 0 if report["result"] == "pass" else 2


def cmd_create_acceptance_record(args) -> int:
    record = build_acceptance_record(
        case_id=args.case_id,
        legacy_source=args.legacy_source,
        core_source=args.core_source,
        legacy_image=args.legacy_image,
        core_image=args.core_image,
        prompt_bundle=args.prompt_bundle,
        generation_result=args.generation_result,
        whitelist=parse_whitelist_args(args.whitelist),
        intentional_differences=parse_intentional_difference_args(args.intentional_difference),
        notes=args.note or [],
        oracle_kind=args.oracle_kind,
    )
    if args.output:
        _write_structured_output(record, Path(args.output), output_format=args.format)
    print_json(record, full=args.full)
    return 0 if record["result"] == "pass" else 2


def cmd_archive_acceptance_case(args) -> int:
    archive = archive_acceptance_case(
        case_id=args.case_id,
        output_dir=args.output_dir,
        legacy_source=args.legacy_source,
        core_source=args.core_source,
        legacy_image=args.legacy_image,
        core_image=args.core_image,
        prompt_bundle=args.prompt_bundle,
        generation_result=args.generation_result,
        whitelist=parse_whitelist_args(args.whitelist),
        intentional_differences=parse_intentional_difference_args(args.intentional_difference),
        notes=args.note or [],
        manifest=args.manifest,
        required_cases=args.required_case or [],
        update_manifest=not args.no_manifest,
        overwrite=args.overwrite,
        record_format=args.format,
        oracle_kind=args.oracle_kind,
    )
    print_json(archive, full=args.full)
    return 0 if archive["result"] == "pass" else 2


def cmd_archive_novelai_acceptance_nodes(args) -> int:
    service = GenerationService()
    artist_ref, artist = _load_novelai_artist_for_nodes(args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    bundle = service.compose_resolved_nodes(
        resolved_nodes,
        extra_prompt=args.extra_prompt or "",
        negative=args.negative or "",
        character_scope=args.character_scope or args.body_scope,
    )
    request = service.build_novelai_request(
        bundle,
        seed=args.seed,
        artist=artist,
        resolved_nodes=resolved_nodes,
        width=args.width,
        height=args.height,
        model=args.model,
        params=_load_json_arg(args.params_json),
    )

    case_dir = _acceptance_case_dir(args.output_dir, args.case_id)
    core_dir = case_dir / "core"
    prompt_bundle_path = core_dir / "prompt_bundle.json"
    render_request_path = core_dir / "render_request.json"
    _write_generated_core_artifact(
        bundle.model_dump(by_alias=True, mode="json"),
        prompt_bundle_path,
        overwrite=args.overwrite,
    )
    _write_generated_core_artifact(
        request.model_dump(by_alias=True, mode="json"),
        render_request_path,
        overwrite=args.overwrite,
    )

    archive = archive_acceptance_case(
        case_id=args.case_id,
        output_dir=args.output_dir,
        legacy_source=args.legacy_source,
        core_source=render_request_path,
        legacy_image=args.legacy_image,
        core_image=args.core_image,
        prompt_bundle=prompt_bundle_path,
        generation_result=args.generation_result,
        whitelist=parse_whitelist_args(args.whitelist),
        intentional_differences=parse_intentional_difference_args(args.intentional_difference),
        notes=args.note or [],
        manifest=args.manifest,
        required_cases=args.required_case or [],
        update_manifest=not args.no_manifest,
        overwrite=args.overwrite,
        record_format=args.format,
        oracle_kind=args.oracle_kind,
    )
    print_json(archive, full=args.full)
    return 0 if archive["result"] == "pass" else 2


def cmd_archive_novelai_acceptance_prompt(args) -> int:
    service = GenerationService()
    bundle, request = _build_novelai_prompt_artifacts(service, args)

    case_dir = _acceptance_case_dir(args.output_dir, args.case_id)
    core_dir = case_dir / "core"
    prompt_bundle_path = core_dir / "prompt_bundle.json"
    render_request_path = core_dir / "render_request.json"
    _write_generated_core_artifact(
        bundle.model_dump(by_alias=True, mode="json"),
        prompt_bundle_path,
        overwrite=args.overwrite,
    )
    _write_generated_core_artifact(
        request.model_dump(by_alias=True, mode="json"),
        render_request_path,
        overwrite=args.overwrite,
    )

    archive = archive_acceptance_case(
        case_id=args.case_id,
        output_dir=args.output_dir,
        legacy_source=args.legacy_source,
        core_source=render_request_path,
        legacy_image=args.legacy_image,
        core_image=args.core_image,
        prompt_bundle=prompt_bundle_path,
        generation_result=args.generation_result,
        whitelist=parse_whitelist_args(args.whitelist),
        intentional_differences=parse_intentional_difference_args(args.intentional_difference),
        notes=args.note or [],
        manifest=args.manifest,
        required_cases=args.required_case or [],
        update_manifest=not args.no_manifest,
        overwrite=args.overwrite,
        record_format=args.format,
        oracle_kind=args.oracle_kind,
    )
    print_json(archive, full=args.full)
    return 0 if archive["result"] == "pass" else 2


def cmd_verify_acceptance_record(args) -> int:
    result = verify_acceptance_record(args.record)
    print_json(result, full=args.full)
    return 0 if result["match"] else 2


def cmd_verify_acceptance_suite(args) -> int:
    result = verify_acceptance_suite(
        args.path,
        required_cases=args.required_case,
        require_minimum_set=args.require_minimum_set,
        require_legacy_oracle=args.require_legacy_oracle,
        require_legacy_evidence=args.require_legacy_evidence,
    )
    print_json(result, full=args.full)
    return 0 if result["match"] else 2


def cmd_verify_core(args) -> int:
    result = run_core_verification(cwd=args.cwd, dry_run=args.dry_run)
    print_json(result, full=args.full)
    return 0 if result["match"] else 2


def cmd_api_compose(args) -> int:
    result = GenerationJsonApi().compose(_load_json_mapping_file(args.request))
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_agent_task(args) -> int:
    result = GenerationJsonApi().agent_task(_load_json_mapping_file(args.request))
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_compose_agent(args) -> int:
    result = GenerationJsonApi().compose_agent(_load_json_mapping_file(args.request))
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_resolve_agent(args) -> int:
    result = GenerationJsonApi().resolve_agent(_load_json_mapping_file(args.request))
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_render_plan(args) -> int:
    result = GenerationJsonApi().render_plan(_load_json_mapping_file(args.request))
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_compose_render_plan(args) -> int:
    result = GenerationJsonApi().compose_render_plan(_load_json_mapping_file(args.request))
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_resolve_compose_render_plan(args) -> int:
    result = GenerationJsonApi().resolve_compose_render_plan(
        _load_json_mapping_file(args.request)
    )
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_resolve_batch_item(args) -> int:
    result = GenerationJsonApi().resolve_batch_item(_load_json_mapping_file(args.request))
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_backend_support(args) -> int:
    result = GenerationJsonApi().backend_support(_load_json_mapping_file(args.request))
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_generate(args) -> int:
    config = _load_command_config(args.config, args)

    def executor(request: RenderRequest, request_data: dict[str, Any]) -> GenerationResult:
        ensure_backend_can_execute(
            request.backend,
            allow_experimental_backend=False,
            entrypoint="api-generate",
            experimental_flag=None,
        )
        return _execute_render_request(
            config,
            request,
            output_dir=args.output_dir or request_data.get("output_dir"),
            image_format=config.defaults.image_format,
            allow_experimental_backend=False,
        )

    result = GenerationJsonApi(generation_executor=executor).generate(
        _load_json_mapping_file(args.request)
    )
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)
    return 0


def cmd_api_plan_batch(args) -> int:
    request_path = Path(args.request)
    data = _load_json_mapping_file(request_path)
    spec, spec_path, inline = _batch_spec_from_api_request(data, request_path)
    run_dir = _batch_run_dir(
        spec,
        output_root=_optional_request_string(data, "output_root"),
        work_root=_optional_request_string(data, "work_root"),
        spec_path=spec_path,
    )
    output_dir = _batch_output_dir(
        spec,
        spec_path=spec_path,
        run_dir=run_dir,
        override=_optional_request_string(data, "output_dir"),
    )
    planner = _build_batch_planner(
        spec,
        spec_path=spec_path,
        config_override=_optional_request_string(data, "config"),
        args=args,
    )
    run_id = _batch_run_id(data)
    tasks = planner.plan(spec, run_dir=run_dir, output_dir=output_dir, run_id=run_id)
    manifest_path = write_initial_manifest(run_dir, tasks)
    _archive_batch_spec_source(
        run_dir,
        spec_path=spec_path,
        spec=spec,
        inline=inline,
        run_id=run_id,
        output_dir=output_dir,
    )
    result = {
        "schema": "tags-machine-core.api-plan-batch-result/v1",
        "run_id": run_id,
        "batch": spec.name,
        "task_count": len(tasks),
        "selector_summary": _batch_selector_summary(tasks),
        "run_dir": str(run_dir),
        "output_dir": str(output_dir),
        "manifest_path": str(manifest_path),
    }
    _emit_api_result(result, args)
    return 0


def cmd_api_run_batch(args) -> int:
    request_path = Path(args.request)
    data = _load_json_mapping_file(request_path)
    spec, spec_path, inline = _batch_spec_from_api_request(data, request_path)
    spec = _batch_spec_with_cli_overrides(
        spec,
        resume=_optional_request_bool(data, "resume"),
        stop_on_error=_optional_request_bool(data, "stop_on_error"),
        fresh=_optional_request_bool(data, "fresh"),
    )
    run_dir = _batch_run_dir(
        spec,
        output_root=_optional_request_string(data, "output_root"),
        work_root=_optional_request_string(data, "work_root"),
        spec_path=spec_path,
    )
    output_dir = _batch_output_dir(
        spec,
        spec_path=spec_path,
        run_dir=run_dir,
        override=_optional_request_string(data, "output_dir"),
    )
    _prepare_fresh_batch_run_dir(run_dir, fresh=spec.run.fresh)
    planner = _build_batch_planner(
        spec,
        spec_path=spec_path,
        config_override=_optional_request_string(data, "config"),
        args=args,
    )
    run_id = _batch_run_id(data, fallback_run_dir=run_dir, fresh=spec.run.fresh)
    tasks = planner.plan(spec, run_dir=run_dir, output_dir=output_dir, run_id=run_id)
    config_path = _batch_config_path(
        spec,
        spec_path=spec_path,
        override=_optional_request_string(data, "config"),
    )
    config = _load_command_config(config_path, args)
    _archive_batch_spec_source(
        run_dir,
        spec_path=spec_path,
        spec=spec,
        inline=inline,
        run_id=run_id,
        output_dir=output_dir,
    )
    execution_run_config = spec.run.model_copy(update={"fresh": False}) if spec.run.fresh else spec.run
    result = BatchRunner().run_tasks(
        run_dir=run_dir,
        tasks=tasks,
        config=config,
        run_config=execution_run_config,
        archive_config=spec.archive,
        report_config=spec.report,
        limit=_optional_request_int(data, "limit"),
        policy_relative_to=spec_path.resolve().parent,
    )
    _emit_api_result(
        {
            "schema": "tags-machine-core.api-run-batch-result/v1",
            "batch": spec.name,
            "run_id": run_id,
            "run_dir": str(run_dir),
            "output_dir": str(output_dir),
            **result,
        },
        args,
    )
    return 0


def cmd_api_resume_batch(args) -> int:
    request_path = Path(args.request)
    data = _load_json_mapping_file(request_path)
    run_dir_value = _optional_request_string(data, "run_dir")
    if not run_dir_value:
        raise ValueError("api-resume-batch request requires run_dir")
    run_dir = Path(run_dir_value)
    source_data = _batch_source_data(run_dir)
    spec, spec_path, _inline = _batch_spec_from_api_request(
        data,
        request_path,
        fallback_run_dir=run_dir,
    )
    spec = _batch_spec_with_cli_overrides(
        spec,
        resume=True,
        stop_on_error=_optional_request_bool(data, "stop_on_error"),
    )
    output_dir = _batch_output_dir(
        spec,
        spec_path=spec_path,
        run_dir=run_dir,
        override=_optional_request_string(data, "output_dir") or source_data.get("output_dir"),
    )
    planner = _build_batch_planner(
        spec,
        spec_path=spec_path,
        config_override=_optional_request_string(data, "config"),
        args=args,
    )
    run_id = _batch_run_id(data, fallback_run_dir=run_dir)
    tasks = planner.plan(spec, run_dir=run_dir, output_dir=output_dir, run_id=run_id)
    config_path = _batch_config_path(
        spec,
        spec_path=spec_path,
        override=_optional_request_string(data, "config"),
    )
    config = _load_command_config(config_path, args)
    result = BatchRunner().run_tasks(
        run_dir=run_dir,
        tasks=tasks,
        config=config,
        run_config=spec.run,
        archive_config=spec.archive,
        report_config=spec.report,
        limit=_optional_request_int(data, "limit"),
        policy_relative_to=spec_path.resolve().parent,
    )
    _emit_api_result(
        {
            "schema": "tags-machine-core.api-resume-batch-result/v1",
            "batch": spec.name,
            "run_id": run_id,
            "run_dir": str(run_dir),
            "output_dir": str(output_dir),
            **result,
        },
        args,
    )
    return 0


def cmd_api_inspect_batch(args) -> int:
    data = _load_json_mapping_file(args.request)
    run_dir_value = _optional_request_string(data, "run_dir")
    if not run_dir_value:
        raise ValueError("api-inspect-batch request requires run_dir")
    run_dir = Path(run_dir_value)
    entries = [_reconciled_manifest_entry(run_dir, entry) for entry in latest_manifest_entries(run_dir)]
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry.status] = counts.get(entry.status, 0) + 1
    _emit_api_result(
        {
            "schema": "tags-machine-core.api-inspect-batch-result/v1",
            "run_dir": str(run_dir),
            "counts": counts,
            "tasks": entries,
        },
        args,
    )
    return 0


def cmd_plan_batch(args) -> int:
    spec_path = Path(args.batch_spec)
    spec = load_batch_spec(spec_path)
    if getattr(args, "preserve_group_record", False):
        spec = spec.model_copy(
            update={"run": spec.run.model_copy(update={"preserve_group_record": True})}
        )
    run_dir = _batch_run_dir(
        spec,
        output_root=args.output_root,
        work_root=args.work_root,
        spec_path=spec_path,
    )
    output_dir = _batch_output_dir(
        spec,
        spec_path=spec_path,
        run_dir=run_dir,
        override=args.output_dir,
    ).resolve()
    planner = _build_batch_planner(
        spec,
        spec_path=spec_path,
        config_override=getattr(args, "config", None),
        args=args,
    )
    run_id = _batch_run_id({}, fallback_run_dir=run_dir)
    tasks = planner.plan(spec, run_dir=run_dir, output_dir=output_dir, run_id=run_id)
    manifest_path = write_initial_manifest(run_dir, tasks)
    _write_batch_source(run_dir, spec_path, run_id=run_id, output_dir=output_dir)
    _copy_batch_spec(run_dir, spec_path)
    print_json(
        {
            "schema": "tags-machine-core.plan-batch-result/v1",
            "run_id": run_id,
            "batch": spec.name,
            "task_count": len(tasks),
            "selector_summary": _batch_selector_summary(tasks),
            "run_dir": str(run_dir),
            "output_dir": str(output_dir),
            "manifest_path": str(manifest_path),
        },
        full=args.full,
    )
    return 0


def cmd_run_batch(args) -> int:
    spec_path = Path(args.batch_spec)
    spec = load_batch_spec(spec_path)
    spec = _batch_spec_with_cli_overrides(
        spec,
        resume=args.resume,
        stop_on_error=args.stop_on_error,
        fresh=args.fresh,
        preserve_group_record=getattr(args, "preserve_group_record", None),
        execution_mode="mock" if args.mock_client else None,
        max_consecutive_failures=getattr(args, "max_consecutive_failures", None),
        no_circuit_breaker=bool(getattr(args, "no_circuit_breaker", False)),
        no_stop_on_fatal_error=bool(getattr(args, "no_stop_on_fatal_error", False)),
    )
    run_dir = _batch_run_dir(
        spec,
        output_root=args.output_root,
        work_root=args.work_root,
        spec_path=spec_path,
    )
    output_dir = _batch_output_dir(
        spec,
        spec_path=spec_path,
        run_dir=run_dir,
        override=args.output_dir,
    ).resolve()
    _prepare_fresh_batch_run_dir(
        run_dir,
        fresh=spec.run.fresh,
        preserve_group_record=spec.run.preserve_group_record,
    )
    planner = _build_batch_planner(
        spec,
        spec_path=spec_path,
        config_override=args.config,
        args=args,
    )
    run_id = _batch_run_id({}, fallback_run_dir=run_dir, fresh=spec.run.fresh)
    tasks = planner.plan(spec, run_dir=run_dir, output_dir=output_dir, run_id=run_id)
    config_path = _batch_config_path(spec, spec_path=spec_path, override=args.config)
    config = _load_command_config(config_path, args)
    _write_batch_source(run_dir, spec_path, run_id=run_id, output_dir=output_dir)
    _copy_batch_spec(run_dir, spec_path)
    execution_run_config = spec.run.model_copy(update={"fresh": False}) if spec.run.fresh else spec.run
    result = BatchRunner().run_tasks(
        run_dir=run_dir,
        tasks=tasks,
        config=config,
        run_config=execution_run_config,
        archive_config=spec.archive,
        report_config=spec.report,
        limit=args.limit,
        policy_relative_to=spec_path.resolve().parent,
    )
    print_json(
        {
            "schema": "tags-machine-core.run-batch-result/v1",
            "batch": spec.name,
            "run_id": run_id,
            "run_dir": str(run_dir),
            "output_dir": str(output_dir),
            **result,
        },
        full=args.full,
    )
    return 0


def cmd_resume_batch(args) -> int:
    run_dir = Path(args.run_dir)
    source_data = _batch_source_data(run_dir)
    spec_path = Path(args.batch_spec) if args.batch_spec else _batch_source_path(run_dir)
    spec = load_batch_spec(spec_path)
    spec = _batch_spec_with_cli_overrides(
        spec,
        resume=True,
        stop_on_error=args.stop_on_error,
        execution_mode="mock" if args.mock_client else None,
        max_consecutive_failures=getattr(args, "max_consecutive_failures", None),
        no_circuit_breaker=bool(getattr(args, "no_circuit_breaker", False)),
        no_stop_on_fatal_error=bool(getattr(args, "no_stop_on_fatal_error", False)),
    )
    output_dir = _batch_output_dir(
        spec,
        spec_path=spec_path,
        run_dir=run_dir,
        override=source_data.get("output_dir"),
    )
    planner = _build_batch_planner(
        spec,
        spec_path=spec_path,
        config_override=args.config,
        args=args,
    )
    run_id = _batch_run_id({}, fallback_run_dir=run_dir)
    tasks = planner.plan(spec, run_dir=run_dir, output_dir=output_dir, run_id=run_id)
    config_path = _batch_config_path(spec, spec_path=spec_path, override=args.config)
    config = _load_command_config(config_path, args)
    result = BatchRunner().run_tasks(
        run_dir=run_dir,
        tasks=tasks,
        config=config,
        run_config=spec.run,
        archive_config=spec.archive,
        report_config=spec.report,
        limit=args.limit,
        policy_relative_to=spec_path.resolve().parent,
    )
    print_json(
        {
            "schema": "tags-machine-core.resume-batch-result/v1",
            "batch": spec.name,
            "run_id": run_id,
            "run_dir": str(run_dir),
            "output_dir": str(output_dir),
            **result,
        },
        full=args.full,
    )
    return 0


def cmd_inspect_batch(args) -> int:
    run_dir = Path(args.run_dir)
    entries = [_reconciled_manifest_entry(run_dir, entry) for entry in latest_manifest_entries(run_dir)]
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry.status] = counts.get(entry.status, 0) + 1
    print_json(
        {
            "schema": "tags-machine-core.inspect-batch-result/v1",
            "run_dir": str(run_dir),
            "counts": counts,
            "tasks": entries,
        },
        full=args.full,
    )
    return 0


def _batch_spec_with_cli_overrides(
    spec,
    *,
    resume: bool | None,
    stop_on_error: bool | None,
    fresh: bool | None = None,
    preserve_group_record: bool | None = None,
    execution_mode: str | None = None,
    max_consecutive_failures: int | None = None,
    no_circuit_breaker: bool = False,
    no_stop_on_fatal_error: bool = False,
):
    run_config = spec.run
    if resume is not None:
        run_config = run_config.model_copy(update={"resume": resume})
    if stop_on_error is not None:
        run_config = run_config.model_copy(update={"stop_on_error": stop_on_error})
    if fresh is not None:
        run_config = run_config.model_copy(update={"fresh": fresh})
    if preserve_group_record is not None:
        run_config = run_config.model_copy(update={"preserve_group_record": preserve_group_record})
    if execution_mode is not None:
        run_config = run_config.model_copy(update={"execution_mode": execution_mode})
    if no_circuit_breaker:
        run_config = run_config.model_copy(update={"max_consecutive_failures": None})
    elif max_consecutive_failures is not None:
        if max_consecutive_failures < 0:
            raise ValueError("max_consecutive_failures must be >= 0")
        run_config = run_config.model_copy(
            update={"max_consecutive_failures": None if max_consecutive_failures == 0 else max_consecutive_failures}
        )
    if no_stop_on_fatal_error:
        run_config = run_config.model_copy(update={"stop_on_fatal_error": False})
    return spec.model_copy(update={"run": run_config})


def _reconciled_manifest_entry(run_dir: Path, entry):
    status_path = run_dir / entry.status_path
    if not status_path.exists():
        return entry
    try:
        status_data = json.loads(status_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return entry
    task_dir = (run_dir / entry.task_path).parent
    artifact_dir = _entry_artifact_dir(run_dir, entry, task_dir=task_dir)
    generation_result_path = entry.generation_result_path
    generation_result = artifact_dir / "generation_result.json"
    if generation_result_path is None and generation_result.exists():
        try:
            generation_result_path = str(generation_result.relative_to(run_dir))
        except ValueError:
            generation_result_path = str(generation_result)
    return entry.model_copy(
        update={
            "status": status_data.get("status", entry.status),
            "attempt": status_data.get("attempt", entry.attempt),
            "generation_result_path": generation_result_path,
            "image_paths": status_data.get("image_paths", entry.image_paths),
            "error": status_data.get("error", entry.error),
        }
    )


def _entry_artifact_dir(run_dir: Path, entry, *, task_dir: Path) -> Path:
    task_path = task_dir / "task.json"
    if task_path.exists():
        try:
            task_data = json.loads(task_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            task_data = {}
        output = task_data.get("output") or {}
        output_dir = output.get("output_dir")
        if isinstance(output_dir, str) and output_dir.strip():
            path = Path(output_dir)
            return path if path.is_absolute() else run_dir / path
        render = task_data.get("render") or {}
        render_output_dir = render.get("output_dir")
        if isinstance(render_output_dir, str) and render_output_dir.strip():
            path = Path(render_output_dir)
            return path if path.is_absolute() else run_dir / path
    if entry.generation_result_path:
        path = run_dir / entry.generation_result_path
        return path.parent
    fallback = run_dir / "outputs" / str(entry.task_id)
    if fallback.exists():
        return fallback
    return task_dir


def _load_json_arg(value: str | None) -> dict:
    if not value:
        return {}
    data = json.loads(value)
    if not isinstance(data, dict):
        raise ValueError("--params-json must be a JSON object")
    return data


def _load_json_mapping_file(path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object: {path}")
    return data


def _batch_spec_from_api_request(
    data: dict[str, Any],
    request_path: Path,
    *,
    fallback_run_dir: Path | None = None,
) -> tuple[BatchSpec, Path, bool]:
    inline_spec = data.get("spec") or data.get("batch")
    if inline_spec is not None:
        if not isinstance(inline_spec, dict):
            raise ValueError("inline batch spec must be a JSON object")
        return load_batch_spec_mapping(inline_spec, base_path=request_path), request_path, True

    raw_path = data.get("batch_spec") or data.get("spec_path")
    if raw_path:
        spec_path = _resolve_request_relative_path(str(raw_path), request_path.parent)
    elif fallback_run_dir is not None:
        spec_path = _batch_source_path(fallback_run_dir)
    else:
        raise ValueError("batch API request requires batch_spec or spec")
    return load_batch_spec(spec_path), spec_path, False


def _resolve_request_relative_path(value: str, base_dir: Path) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    request_relative = base_dir / path
    return request_relative if request_relative.exists() else path


def _archive_batch_spec_source(
    run_dir: str | Path,
    *,
    spec_path: Path,
    spec: BatchSpec,
    inline: bool,
    run_id: str,
    output_dir: str | Path,
) -> None:
    if inline:
        root = Path(run_dir)
        root.mkdir(parents=True, exist_ok=True)
        (root / "batch.yaml").write_text(
            yaml.safe_dump(
                spec.model_dump(by_alias=True, mode="json"),
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        _write_batch_source(
            root,
            spec_path,
            run_id=run_id,
            output_dir=output_dir,
            source="inline_api_request",
            request_path=spec_path,
        )
        return
    _write_batch_source(run_dir, spec_path, run_id=run_id, output_dir=output_dir)
    _copy_batch_spec(run_dir, spec_path)


def _optional_request_string(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_request_bool(data: dict[str, Any], key: str) -> bool | None:
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{key} must be a boolean")


def _optional_request_int(data: dict[str, Any], key: str) -> int | None:
    value = data.get(key)
    if value is None or value == "":
        return None
    return int(value)


def _emit_api_result(result: dict[str, Any], args) -> None:
    if args.output:
        _write_structured_output(result, Path(args.output), output_format=args.format)
    print_json(result, full=args.full)


def _load_render_request(path: str | Path) -> RenderRequest:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected RenderRequest JSON object: {path}")
    return RenderRequest.model_validate(data)


def _batch_work_dir(spec, *, output_root: str | None = None, work_root: str | None = None, spec_path: Path | None = None) -> Path:
    resolved_work_root = work_root or spec.work_root
    if resolved_work_root:
        return _batch_relative_path(resolved_work_root, spec_path=spec_path) / spec.name
    if output_root:
        return _batch_relative_path(output_root, spec_path=spec_path) / spec.name
    if spec.output_root:
        return _batch_relative_path(spec.output_root, spec_path=spec_path) / spec.name
    if spec_path is not None:
        return spec_path.parent / spec.name
    return Path(spec.name)


def _batch_run_dir(spec, *, output_root: str | None, work_root: str | None = None, spec_path: Path | None = None) -> Path:
    return _batch_work_dir(spec, output_root=output_root, work_root=work_root, spec_path=spec_path)


def _prepare_fresh_batch_run_dir(
    run_dir: str | Path,
    *,
    fresh: bool,
    preserve_group_record: bool = False,
) -> None:
    path = Path(run_dir)
    if fresh and path.exists():
        if preserve_group_record:
            state_file = path / "state" / "action_groups.json"
            saved_state = state_file.read_bytes() if state_file.exists() else None
            shutil.rmtree(path)
            if saved_state:
                state_file.parent.mkdir(parents=True, exist_ok=True)
                state_file.write_bytes(saved_state)
        else:
            shutil.rmtree(path)


def _batch_output_dir(
    spec,
    *,
    spec_path: Path,
    run_dir: Path,
    override: str | None = None,
) -> Path:
    raw = override or spec.output_dir
    if raw:
        return resolve_batch_output_path(
            _batch_relative_path(raw, spec_path=spec_path)
        )
    return run_dir / "outputs"


def _batch_relative_path(value: str | Path, *, spec_path: Path | None) -> Path:
    path = Path(value)
    if path.is_absolute() or spec_path is None:
        return path
    return spec_path.parent / path


def _batch_selector_summary(tasks) -> dict[str, Any]:
    role_counts = Counter()
    artist_counts = Counter()
    action_group_counts = Counter()
    composer_counts = Counter()
    prompt_count = 0
    for task in tasks:
        composer_counts[task.composer] += 1
        if task.prompt:
            prompt_count += 1
        if task.render.artist:
            artist_counts[task.render.artist] += 1
        if task.source.get("action_group"):
            action_group_counts[task.source["action_group"]] += 1
        for node in task.nodes:
            role_counts[node.role] += 1
    return {
        "tasks": len(tasks),
        "composers": dict(composer_counts),
        "node_roles": dict(role_counts),
        "artists": dict(artist_counts),
        "action_groups": dict(action_group_counts),
        "prompts": prompt_count,
    }


def _batch_config_path(spec, *, spec_path: Path, override: str | None) -> Path:
    if override:
        return Path(override)
    raw = Path(spec.config)
    if raw.is_absolute():
        return _prefer_local_config_path(raw)
    if raw.exists():
        return _prefer_local_config_path(raw)
    return _prefer_local_config_path(spec_path.parent / raw)


def _build_batch_planner(
    spec,
    *,
    spec_path: Path,
    config_override: str | None,
    args=None,
) -> BatchPlanner:
    config_path = _batch_config_path(spec, spec_path=spec_path, override=config_override)
    policy_provider = _policy_provider_from_config(config_path, args)
    return BatchPlanner(
        base_dir=spec_path.parent,
        policy_provider=policy_provider,
    )


def _prefer_local_config_path(path: Path) -> Path:
    if path.name != "local.example.yaml":
        return path
    local_path = path.with_name("local.yaml")
    if local_path.exists():
        return local_path
    return path


def _write_batch_source(
    run_dir: str | Path,
    spec_path: Path,
    *,
    run_id: str,
    output_dir: str | Path,
    source: str = "file",
    request_path: Path | None = None,
) -> Path:
    root = Path(run_dir)
    root.mkdir(parents=True, exist_ok=True)
    data = {
        "schema": "tags-machine-core.batch-source/v1",
        "source": source,
        "spec_path": str(spec_path.resolve()),
        "run_id": run_id,
        "work_root": str(root.resolve()),
        "output_dir": str(Path(output_dir).resolve()),
    }
    if request_path is not None:
        data["request_path"] = str(request_path.resolve())
    path = root / "batch_source.json"
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def _batch_source_data(run_dir: str | Path) -> dict[str, Any]:
    source_path = Path(run_dir) / "batch_source.json"
    if not source_path.exists():
        return {}
    try:
        data = json.loads(source_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _copy_batch_spec(run_dir: str | Path, spec_path: Path) -> Path:
    target = Path(run_dir) / "batch.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(spec_path, target)
    return target


def _batch_source_path(run_dir: str | Path) -> Path:
    data = _batch_source_data(run_dir)
    value = data.get("spec_path")
    if value:
        return Path(value)
    fallback = Path(run_dir) / "batch.yaml"
    if fallback.exists():
        return fallback
    raise FileNotFoundError(
        f"Cannot resume batch without batch_source.json or batch.yaml under {run_dir}"
    )


def _batch_run_id(
    data: dict[str, Any],
    *,
    fallback_run_dir: Path | None = None,
    fresh: bool = False,
) -> str:
    value = data.get("run_id")
    if isinstance(value, str) and value.strip():
        return value.strip()
    if fallback_run_dir is not None and not fresh:
        source_path = Path(fallback_run_dir) / "batch_source.json"
        if source_path.exists():
            try:
                source_data = json.loads(source_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                source_data = {}
            run_id = source_data.get("run_id")
            if isinstance(run_id, str) and run_id.strip():
                return run_id.strip()
    return uuid4().hex[:8]


def _read_prompt_value(args) -> str:
    if getattr(args, "prompt_file", None):
        return Path(args.prompt_file).read_text(encoding="utf-8").strip()
    return str(args.prompt or "").strip()


def _build_bundle(service: GenerationService, args):
    return service.compose_full_prompt(
        prompt=args.prompt,
        negative=args.negative or "",
        prompt_policy=_prompt_policy_from_args(args, target="full_prompt"),
    )


def _build_bundle_from_nodes(
    service: GenerationService,
    args,
):
    resolved_nodes = _read_resolved_nodes(args)
    if resolved_nodes:
        return service.compose_resolved_nodes(
            resolved_nodes,
            extra_prompt=args.extra_prompt or "",
            negative=args.negative or "",
            character_scope=args.character_scope,
            body_scope=args.body_scope,
            prompt_policy=_prompt_policy_from_args(args, target="script"),
        )
    character, action, background = _read_node_inputs(args)
    return service.compose_nodes(
        character=character,
        action=action,
        background=background,
        extra_prompt=args.extra_prompt or "",
        negative=args.negative or "",
        character_scope=args.character_scope,
        body_scope=args.body_scope,
        prompt_policy=_prompt_policy_from_args(args, target="script"),
    )


def _build_prompt_artifacts(service: GenerationService, args):
    backend = getattr(args, "backend", "novelai")
    if backend == "novelai":
        return _build_novelai_prompt_artifacts(service, args)
    if getattr(args, "composer", "full") == "agent":
        return _build_backend_agent_prompt_artifacts(service, args, backend=backend)

    prompt = _read_prompt_value(args)
    if not prompt:
        raise ValueError("run-prompt requires --prompt or --prompt-file")
    artist_ref, artist = _load_render_artist(args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    bundle = service.compose_full_prompt(
        prompt=prompt,
        negative=args.negative or "",
        prompt_policy=_prompt_policy_from_args(args, target="full_prompt"),
    )
    params = _load_json_arg(args.params_json)
    params["n_samples"] = args.nt
    request = service.build_render_request(
        bundle,
        backend=backend,
        seed=args.seed,
        artist=artist,
        resolved_nodes=resolved_nodes,
        width=args.width,
        height=args.height,
        model=_backend_model_arg(args, backend=backend),
        action=_render_action(backend),
        params=params,
        prompt_policy=_prompt_policy_from_args(args, target="full_prompt"),
        policy_target="full_prompt",
    )
    return bundle, request


def _build_backend_agent_prompt_artifacts(service: GenerationService, args, *, backend: str):
    artist_ref, artist = _load_render_artist(args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    cache = PromptCache(args.cache_dir) if args.cache_dir else None
    result = load_agent_result(args.agent_result) if args.agent_result else None
    prompt = _read_prompt_value(args)
    task_negative = args.negative or ""
    if prompt and result is None:
        result = {
            "positive": prompt,
            "negative": args.negative or "",
            "character_scope": args.character_scope or args.body_scope,
        }
        task_negative = ""
    bundle = service.compose_resolved_nodes_with_agent(
        resolved_nodes,
        extra_prompt=args.extra_prompt or "",
        negative=task_negative,
        character_scope=args.character_scope or args.body_scope,
        instructions=_agent_instructions(args),
        agent_model=args.agent_model,
        result=result,
        cache=cache,
    )
    params = _load_json_arg(args.params_json)
    params["n_samples"] = args.nt
    request = service.build_render_request(
        bundle,
        backend=backend,
        seed=args.seed,
        artist=artist,
        resolved_nodes=resolved_nodes,
        width=args.width,
        height=args.height,
        model=_backend_model_arg(args, backend=backend),
        action=_render_action(backend),
        params=params,
        prompt_policy=_prompt_policy_from_args(args, target="agent"),
        policy_target="agent",
    )
    return bundle, request


def _build_action_artifacts(service: GenerationService, args):
    backend = getattr(args, "backend", "novelai")
    if backend == "novelai":
        return _build_novelai_action_artifacts(service, args)

    artist_ref, artist = _load_render_artist(args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    bundle = service.compose_resolved_nodes(
        resolved_nodes,
        extra_prompt=args.extra_prompt or "",
        negative=args.negative or "",
        character_scope=args.character_scope or args.body_scope,
        prompt_policy=_prompt_policy_from_args(args, target="script"),
    )
    params = _load_json_arg(args.params_json)
    params["n_samples"] = args.nt
    request = service.build_render_request(
        bundle,
        backend=backend,
        seed=args.seed,
        artist=artist,
        resolved_nodes=resolved_nodes,
        width=args.width,
        height=args.height,
        model=_backend_model_arg(args, backend=backend),
        action=_render_action(backend),
        params=params,
        prompt_policy=_prompt_policy_from_args(args, target="script"),
        policy_target="script",
    )
    return bundle, request


def _backend_model_arg(args, *, backend: str) -> str | None:
    if backend == "novelai":
        return args.model
    return None


def _build_novelai_prompt_artifacts(service: GenerationService, args):
    if getattr(args, "composer", "full") == "agent":
        return _build_novelai_agent_prompt_artifacts(service, args)
    prompt = _read_prompt_value(args)
    if not prompt:
        raise ValueError("run-prompt requires --prompt or --prompt-file unless --composer agent is used")
    artist_ref, artist = _load_novelai_artist_for_prompt(args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    policy = _prompt_policy_from_args(args, target="full_prompt")
    bundle = service.compose_full_prompt(
        prompt=prompt,
        negative=args.negative or "",
        prompt_policy=policy,
    )
    params = _load_json_arg(args.params_json)
    params["n_samples"] = args.nt
    request = service.build_novelai_request(
        bundle,
        seed=args.seed,
        artist=artist,
        width=args.width,
        height=args.height,
        model=args.model,
        params=params,
        prompt_policy=policy,
        policy_target="full_prompt",
        resolved_nodes=resolved_nodes,
    )
    return bundle, request


def _build_novelai_agent_prompt_artifacts(service: GenerationService, args):
    artist_ref, artist = _load_novelai_artist_for_prompt(args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    cache = PromptCache(args.cache_dir) if args.cache_dir else None
    result = load_agent_result(args.agent_result) if args.agent_result else None
    prompt = _read_prompt_value(args)
    task_negative = args.negative or ""
    if prompt and result is None:
        result = {
            "positive": prompt,
            "negative": args.negative or "",
            "character_scope": args.character_scope or args.body_scope,
        }
        task_negative = ""
    bundle = service.compose_resolved_nodes_with_agent(
        resolved_nodes,
        extra_prompt=args.extra_prompt or "",
        negative=task_negative,
        character_scope=args.character_scope or args.body_scope,
        instructions=_agent_instructions(args),
        agent_model=args.agent_model,
        result=result,
        cache=cache,
    )
    params = _load_json_arg(args.params_json)
    params["n_samples"] = args.nt
    request = service.build_novelai_request(
        bundle,
        seed=args.seed,
        artist=artist,
        width=args.width,
        height=args.height,
        model=args.model,
        params=params,
        resolved_nodes=resolved_nodes,
        prompt_policy=_prompt_policy_from_args(args, target="agent"),
        policy_target="agent",
    )
    return bundle, request


def _build_novelai_action_artifacts(service: GenerationService, args):
    artist_ref, artist = _load_novelai_artist_for_nodes(args)
    resolved_nodes = _read_resolved_nodes(args, artist_ref=artist_ref, artist=artist)
    policy = _prompt_policy_from_args(args, target="script")
    bundle = service.compose_resolved_nodes(
        resolved_nodes,
        extra_prompt=args.extra_prompt or "",
        negative=args.negative or "",
        character_scope=args.character_scope or args.body_scope,
        prompt_policy=policy,
    )
    params = _load_json_arg(args.params_json)
    params["n_samples"] = args.nt
    request = service.build_novelai_request(
        bundle,
        seed=args.seed,
        artist=artist,
        width=args.width,
        height=args.height,
        model=args.model,
        params=params,
        resolved_nodes=resolved_nodes,
        prompt_policy=policy,
        policy_target="script",
    )
    return bundle, request


def _prompt_policy_from_args(args, *, target: str):
    profile = getattr(args, "prompt_policy_profile", None)
    enabled_rules = getattr(args, "prompt_policy_rule", None) or []
    disabled_rules = getattr(args, "no_prompt_policy_rule", None) or []
    if not profile and not enabled_rules and not disabled_rules:
        config_path = getattr(args, "config", None)
        if config_path:
            return _policy_provider_from_config(config_path, args).default_config
        return None
    apply_to = {
        "script": False,
        "agent": False,
        "full_prompt": False,
    }
    apply_to[target] = True
    return {
        "require": profile or "balanced",
        "enabled": True,
        "apply_to": apply_to,
        "enabled_rules": enabled_rules,
        "disabled_rules": disabled_rules,
        "normalization": {
            "output_style": getattr(args, "prompt_policy_output_style", "underscore"),
        },
    }


def _generation_service_for_args(args, *, config=None) -> GenerationService:
    """为命令入口注入旧 design 根目录和 Policy 相对路径上下文。"""
    config_path = getattr(args, "config", None)
    if config is None and config_path:
        config = _load_command_config(config_path, args)
    if config is None:
        return GenerationService()
    return GenerationService(
        policy_provider=build_prompt_policy_provider(
            config,
            config_path=config_path,
        ),
        design_root=config.legacy.design_root,
        policy_relative_to=(Path(config_path).resolve().parent if config_path else None),
    )


def _read_node_inputs(args):
    reader = NodeReader()
    character = reader.read(args.character) if args.character else None
    action = reader.read(args.action) if args.action else None
    background = reader.read(args.background) if args.background else None
    return character, action, background


def _read_resolved_nodes(
    args,
    *,
    artist_ref: str | None = None,
    artist=None,
) -> ResolvedNodeSet:
    reader = NodeReader()
    artist_filter = _artist_input_filter_for_args(args)
    items: list[tuple[str, str, object]] = []
    if artist is not None and artist_ref:
        items.append(("artist", artist_ref, artist))
    elif getattr(args, "artist_node", None):
        node = _read_artist_path(args.artist_node)
        items.append(("artist", node.id, node))
    for role, attr in (
        ("character", "character"),
        ("action", "action"),
        ("background", "background"),
    ):
        value = getattr(args, attr, None)
        if value:
            items.append((role, str(value), reader.read(value)))
    for value in getattr(args, "node", None) or []:
        node_input = NodeInput.parse(value)
        items.append((node_input.role, node_input.ref, reader.read(node_input.ref)))

    items.sort(key=lambda item: node_role_order(item[0]))

    role_counts: dict[str, int] = {}
    resolved: list[ResolvedNode] = []
    for role, ref, node in items:
        if role == "artist":
            node = artist_filter.apply(node)
        index = role_counts.get(role, 0)
        role_counts[role] = index + 1
        resolved.append(ResolvedNode(role=role, ref=ref, index=index, node=node))
    return ResolvedNodeSet(resolved)


def _read_artist_path(value: str | Path):
    # 旧画风目录只有 tags.txt：通用 NodeReader 会把整行当成 prompt.positive，画风串会被叠两次；
    # 和 Web 一样交给 NovelAIArtistRepository，归一成 renderers.novelai 的前后缀。
    path = Path(value)
    if is_legacy_artist_dir(path):
        return NovelAIArtistRepository(path.parent.parent).load_node(str(path.resolve()))
    return NodeReader().read(value)


def _load_render_artist(args):
    artist_filter = _artist_input_filter_for_args(args)
    if getattr(args, "artist_node", None):
        node = _read_artist_path(args.artist_node)
        return str(args.artist_node), artist_filter.apply(node)
    artist_ref = getattr(args, "artist", None)
    if artist_ref and Path(artist_ref).exists():
        node = _read_artist_path(artist_ref)
        return artist_ref, artist_filter.apply(node)
    if artist_ref and getattr(args, "config", None):
        config = _load_command_config(args.config, args)
        node = NovelAIArtistRepository(config.legacy.design_root).load_node(artist_ref)
        return artist_ref, artist_filter.apply(node)
    return artist_ref, None


def _artist_input_filter_for_args(args) -> ArtistInputFilter:
    config_path = getattr(args, "config", None)
    if not config_path:
        return ArtistInputFilter()
    config = _load_command_config(config_path, args)
    return ArtistInputFilter(config.artist_input_filter)


def _load_novelai_artist_for_nodes(args):
    return _load_render_artist(args)


def _load_novelai_artist_for_prompt(args):
    return _load_render_artist(args)


def _render_action(backend: str) -> str:
    return "generate" if backend == "novelai" else "render-plan"


def _write_structured_output(data: dict, path: Path, *, output_format: str | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    format_name = output_format
    if format_name == "auto":
        format_name = "yaml" if path.suffix.lower() in {".yaml", ".yml"} else "json"
    if format_name == "yaml":
        path.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        return
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_generated_core_artifact(data: dict, path: Path, *, overwrite: bool) -> None:
    # Write core acceptance artifacts without replacing existing manual archives.
    if path.exists() and not overwrite:
        raise FileExistsError(f"Output already exists, pass --overwrite to replace: {path}")
    _write_structured_output(data, path, output_format="json")


def _acceptance_case_dir(output_dir: str | Path, case_id: str) -> Path:
    value = str(case_id).strip()
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError(f"case_id must be a plain directory name: {case_id!r}")
    return Path(output_dir) / value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Tags Machine Core CLI")
    subparsers = parser.add_subparsers(dest="command")
    log_parent = argparse.ArgumentParser(add_help=False)
    log_parent.add_argument(
        "--log-level",
        choices=("trace", "info", "warning", "error"),
        help="Write diagnostic logs to stderr; defaults to TAGS_MACHINE_CORE_LOG_LEVEL or error",
    )
    output_parent = argparse.ArgumentParser(add_help=False, parents=[log_parent])
    output_parent.add_argument(
        "--full",
        action="store_true",
        help="Print full JSON without truncating long image/base64 fields",
    )

    add_task_tools_subparser(subparsers, output_parent=output_parent)
    add_action_resolver_subparser(subparsers, output_parent=output_parent)
    add_knowledge_base_subparser(subparsers, output_parent=log_parent)
    add_contract_subparser(subparsers, output_parent=output_parent)

    compose = subparsers.add_parser("compose", parents=[output_parent], help="Build a PromptBundle")
    compose.add_argument("--prompt", required=True)
    compose.add_argument("--negative")
    _add_prompt_policy_arguments(compose)
    compose.set_defaults(func=cmd_compose)

    compose_nodes = subparsers.add_parser(
        "compose-nodes",
        parents=[output_parent],
        help="Build a PromptBundle from structured nodes",
    )
    _add_node_compose_arguments(compose_nodes)
    compose_nodes.set_defaults(func=cmd_compose_nodes)

    agent_task_nodes = subparsers.add_parser(
        "agent-task-nodes",
        parents=[output_parent],
        help="Build an agent-readable prompt composition task",
    )
    _add_node_compose_arguments(agent_task_nodes)
    _add_agent_arguments(agent_task_nodes, result=False)
    agent_task_nodes.set_defaults(func=cmd_agent_task_nodes)

    compose_agent_nodes = subparsers.add_parser(
        "compose-agent-nodes",
        parents=[output_parent],
        help="Build a PromptBundle from an agent composition result",
    )
    _add_node_compose_arguments(compose_agent_nodes)
    _add_agent_arguments(compose_agent_nodes, result=True)
    compose_agent_nodes.set_defaults(func=cmd_compose_agent_nodes)

    render_plan = subparsers.add_parser(
        "render-plan",
        parents=[output_parent],
        help="Build a RenderRequest",
    )
    render_plan.add_argument("--prompt", required=True)
    render_plan.add_argument("--negative")
    render_plan.add_argument("--artist")
    render_plan.add_argument("--artist-node", help="Path to a structured artist node")
    render_plan.add_argument("--backend", default="novelai", choices=RENDER_BACKENDS)
    render_plan.add_argument("--seed", type=int)
    render_plan.add_argument("--width", type=int, default=1024)
    render_plan.add_argument("--height", type=int, default=1024)
    render_plan.add_argument("--model")
    render_plan.add_argument("--params-json", help="Extra renderer params as a JSON object")
    render_plan.add_argument("--config", help="Load artist nodes through this config file")
    _add_prompt_policy_arguments(render_plan)
    render_plan.set_defaults(func=cmd_render_plan)

    render_plan_nodes = subparsers.add_parser(
        "render-plan-nodes",
        parents=[output_parent],
        help="Build a RenderRequest from structured nodes",
    )
    _add_node_compose_arguments(render_plan_nodes)
    render_plan_nodes.add_argument("--artist")
    render_plan_nodes.add_argument("--artist-node", help="Path to a structured artist node")
    render_plan_nodes.add_argument("--backend", default="novelai", choices=RENDER_BACKENDS)
    render_plan_nodes.add_argument("--seed", type=int)
    render_plan_nodes.add_argument("--width", type=int, default=1024)
    render_plan_nodes.add_argument("--height", type=int, default=1024)
    render_plan_nodes.add_argument("--model")
    render_plan_nodes.add_argument("--params-json", help="Extra renderer params as a JSON object")
    render_plan_nodes.add_argument("--config", help="Load artist nodes through this config file")
    render_plan_nodes.set_defaults(func=cmd_render_plan_nodes)

    run_prompt = subparsers.add_parser(
        "run-prompt",
        parents=[output_parent],
        help="Run or plan a full character+action prompt with a renderer artist node",
    )
    _add_prompt_run_arguments(
        run_prompt,
        output_options=True,
        prompt_required=False,
        agent_options=True,
    )
    run_prompt.add_argument(
        "--dry-run",
        action="store_true",
        help="Only print PromptBundle and RenderRequest; do not call the backend",
    )
    run_prompt.add_argument("--config", help="Load runtime config and artist nodes")
    _add_comfyui_target_argument(run_prompt)
    run_prompt.set_defaults(func=cmd_run_prompt)

    run_action = subparsers.add_parser(
        "run-action",
        parents=[output_parent],
        help="Compose character/action nodes and run a generation backend",
    )
    _add_node_compose_arguments(run_action)
    _add_novelai_render_arguments(run_action)
    run_action.add_argument("--backend", default="novelai", choices=RENDER_BACKENDS)
    run_action.add_argument(
        "--dry-run",
        action="store_true",
        help="Only print PromptBundle and RenderRequest; do not call the backend",
    )
    run_action.add_argument("--config", help="Load runtime config and artist nodes")
    _add_comfyui_target_argument(run_action)
    run_action.set_defaults(func=cmd_run_action)

    plan_batch = subparsers.add_parser(
        "plan-batch",
        parents=[output_parent],
        help="Expand a BatchSpec into tasks without calling NovelAI",
    )
    plan_batch.add_argument("batch_spec")
    plan_batch.add_argument("--output-root")
    plan_batch.add_argument("--work-root")
    plan_batch.add_argument("--output-dir")
    plan_batch.add_argument(
        "--preserve-group-record",
        action="store_true",
        help="Preserve action group state (action_groups.json) when planning",
    )
    plan_batch.set_defaults(func=cmd_plan_batch)

    run_batch = subparsers.add_parser(
        "run-batch",
        parents=[output_parent],
        help="Run a BatchSpec through the generation pipeline",
    )
    run_batch.add_argument("batch_spec")
    run_batch.add_argument("--config", help="Override BatchSpec config")
    run_batch.add_argument("--output-root")
    run_batch.add_argument("--work-root")
    run_batch.add_argument("--output-dir")
    run_batch.add_argument("--limit", type=int)
    run_batch.add_argument(
        "--resume",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Override BatchSpec run.resume",
    )
    run_batch.add_argument(
        "--stop-on-error",
        action="store_true",
        default=None,
        help="Stop the batch after the first failed task",
    )
    run_batch.add_argument(
        "--max-consecutive-failures",
        type=int,
        default=None,
        help="Override run.max_consecutive_failures (0 disables consecutive-failure circuit breaker)",
    )
    run_batch.add_argument(
        "--no-circuit-breaker",
        action="store_true",
        help="Disable consecutive-failure circuit breaker (keeps 401/402/403 fatal-error stop)",
    )
    run_batch.add_argument(
        "--no-stop-on-fatal-error",
        action="store_true",
        help="Do not stop immediately on 401/402/403 fatal errors",
    )
    run_batch.add_argument(
        "--fresh",
        action="store_true",
        help="Start from scratch and clear the existing batch run directory before planning/running",
    )
    run_batch.add_argument(
        "--preserve-group-record",
        action="store_true",
        help="Preserve action group state (action_groups.json) across fresh batch runs",
    )
    run_batch.add_argument(
        "--mock-client",
        action="store_true",
        help="Run the full batch pipeline but replace backend API calls with local mock images and payload archives",
    )
    _add_comfyui_target_argument(run_batch)
    run_batch.set_defaults(func=cmd_run_batch)

    resume_batch = subparsers.add_parser(
        "resume-batch",
        parents=[output_parent],
        help="Resume a previous batch run directory",
    )
    resume_batch.add_argument("run_dir")
    resume_batch.add_argument("--batch-spec", help="Override stored source BatchSpec")
    resume_batch.add_argument("--config", help="Override BatchSpec config")
    resume_batch.add_argument("--limit", type=int)
    resume_batch.add_argument(
        "--mock-client",
        action="store_true",
        help="Resume with local mock images instead of backend API calls",
    )
    resume_batch.add_argument(
        "--stop-on-error",
        action="store_true",
        default=None,
        help="Stop the resumed batch after the first failed task",
    )
    resume_batch.add_argument(
        "--max-consecutive-failures",
        type=int,
        default=None,
        help="Override run.max_consecutive_failures (0 disables consecutive-failure circuit breaker)",
    )
    resume_batch.add_argument(
        "--no-circuit-breaker",
        action="store_true",
        help="Disable consecutive-failure circuit breaker (keeps 401/402/403 fatal-error stop)",
    )
    resume_batch.add_argument(
        "--no-stop-on-fatal-error",
        action="store_true",
        help="Do not stop immediately on 401/402/403 fatal errors",
    )
    _add_comfyui_target_argument(resume_batch)
    resume_batch.set_defaults(func=cmd_resume_batch)

    inspect_batch = subparsers.add_parser(
        "inspect-batch",
        parents=[output_parent],
        help="Inspect a batch run manifest",
    )
    inspect_batch.add_argument("run_dir")
    inspect_batch.set_defaults(func=cmd_inspect_batch)

    api_plan_batch = subparsers.add_parser(
        "api-plan-batch",
        parents=[output_parent],
        help="Plan a BatchSpec from a JSON API request without calling NovelAI",
    )
    _add_api_request_arguments(api_plan_batch)
    api_plan_batch.set_defaults(func=cmd_api_plan_batch)

    api_run_batch = subparsers.add_parser(
        "api-run-batch",
        parents=[output_parent],
        help="Run a BatchSpec from a JSON API request through the generation pipeline",
    )
    _add_api_request_arguments(api_run_batch)
    api_run_batch.set_defaults(func=cmd_api_run_batch)

    api_resume_batch = subparsers.add_parser(
        "api-resume-batch",
        parents=[output_parent],
        help="Resume a batch run from a JSON API request",
    )
    _add_api_request_arguments(api_resume_batch)
    api_resume_batch.set_defaults(func=cmd_api_resume_batch)

    api_inspect_batch = subparsers.add_parser(
        "api-inspect-batch",
        parents=[output_parent],
        help="Inspect a batch run from a JSON API request",
    )
    _add_api_request_arguments(api_inspect_batch)
    api_inspect_batch.set_defaults(func=cmd_api_inspect_batch)

    api_compose = subparsers.add_parser(
        "api-compose",
        parents=[output_parent],
        help="Build a PromptBundle from a JSON API request file",
    )
    _add_api_request_arguments(api_compose)
    api_compose.set_defaults(func=cmd_api_compose)

    api_agent_task = subparsers.add_parser(
        "api-agent-task",
        parents=[output_parent],
        help="Build an agent-readable composition task from a JSON API request file",
    )
    _add_api_request_arguments(api_agent_task)
    api_agent_task.set_defaults(func=cmd_api_agent_task)

    api_compose_agent = subparsers.add_parser(
        "api-compose-agent",
        parents=[output_parent],
        help="Build a PromptBundle from an agent JSON API request file",
    )
    _add_api_request_arguments(api_compose_agent)
    api_compose_agent.set_defaults(func=cmd_api_compose_agent)

    api_resolve_agent = subparsers.add_parser(
        "api-resolve-agent",
        parents=[output_parent],
        help="Return a cached/ready PromptBundle or an AgentCompositionTask",
    )
    _add_api_request_arguments(api_resolve_agent)
    api_resolve_agent.set_defaults(func=cmd_api_resolve_agent)

    api_render_plan = subparsers.add_parser(
        "api-render-plan",
        parents=[output_parent],
        help="Build a RenderRequest from a JSON API request file",
    )
    _add_api_request_arguments(api_render_plan)
    api_render_plan.set_defaults(func=cmd_api_render_plan)

    api_compose_render_plan = subparsers.add_parser(
        "api-compose-render-plan",
        parents=[output_parent],
        help="Build PromptBundle and RenderRequest from one JSON API request file",
    )
    _add_api_request_arguments(api_compose_render_plan)
    api_compose_render_plan.set_defaults(func=cmd_api_compose_render_plan)

    api_resolve_compose_render_plan = subparsers.add_parser(
        "api-resolve-compose-render-plan",
        parents=[output_parent],
        help="Return a ready PromptBundle+RenderRequest or an AgentCompositionTask",
    )
    _add_api_request_arguments(api_resolve_compose_render_plan)
    api_resolve_compose_render_plan.set_defaults(
        func=cmd_api_resolve_compose_render_plan
    )

    api_resolve_batch_item = subparsers.add_parser(
        "api-resolve-batch-item",
        parents=[output_parent],
        help="Resolve one batch item to ready PromptBundle+RenderRequest or AgentCompositionTask",
    )
    _add_api_request_arguments(api_resolve_batch_item)
    api_resolve_batch_item.set_defaults(func=cmd_api_resolve_batch_item)

    api_backend_support = subparsers.add_parser(
        "api-backend-support",
        parents=[output_parent],
        help="Return backend support policy from a JSON API request file",
    )
    _add_api_request_arguments(api_backend_support)
    api_backend_support.set_defaults(func=cmd_api_backend_support)

    api_generate = subparsers.add_parser(
        "api-generate",
        parents=[output_parent],
        help="Execute a RenderRequest JSON API request and return a GenerationResult",
    )
    _add_api_request_arguments(api_generate)
    api_generate.add_argument("--config", required=True, help="Load runtime and NovelAI config")
    api_generate.add_argument("--output-dir", help="Override generated image output directory")
    _add_comfyui_target_argument(api_generate)
    api_generate.set_defaults(func=cmd_api_generate)

    generate = subparsers.add_parser(
        "generate",
        parents=[output_parent],
        help="Generate image(s) with NovelAI",
    )
    generate.add_argument("--prompt", required=True)
    generate.add_argument("--negative")
    generate.add_argument("--artist")
    generate.add_argument("--artist-node", help="Path to a structured artist node")
    generate.add_argument("--seed", type=int)
    generate.add_argument("--width", type=int, default=1024)
    generate.add_argument("--height", type=int, default=1024)
    generate.add_argument("--model", default="nai-diffusion-4-5-full")
    generate.add_argument("--params-json", help="Extra renderer params as a JSON object")
    generate.add_argument("--config", required=True, help="Load runtime and NovelAI config")
    generate.add_argument("--output-dir", help="Override output directory")
    _add_prompt_policy_arguments(generate)
    generate.set_defaults(func=cmd_generate)

    execute_render_request = subparsers.add_parser(
        "execute-render-request",
        parents=[output_parent],
        help="Execute a serialized RenderRequest with its backend client",
    )
    execute_render_request.add_argument("request", help="Path to RenderRequest JSON")
    execute_render_request.add_argument("--config", required=True, help="Load backend config")
    execute_render_request.add_argument("--output-dir", help="Override output directory")
    execute_render_request.add_argument(
        "--client-id",
        help="Optional ComfyUI client_id when queueing a prompt",
    )
    execute_render_request.add_argument(
        "--comfyui-no-wait",
        action="store_true",
        help="Only queue a ComfyUI prompt and return prompt_id without polling history",
    )
    execute_render_request.add_argument(
        "--comfyui-poll-interval",
        type=float,
        default=1.0,
        help="Seconds between ComfyUI history polls",
    )
    execute_render_request.add_argument(
        "--comfyui-max-wait-seconds",
        type=float,
        help="Maximum seconds to wait for ComfyUI output; defaults to comfyui.timeout",
    )
    execute_render_request.add_argument(
        "--allow-experimental-backend",
        action="store_true",
        help="Allow executing pre-v1 ComfyUI/SD clients; NovelAI is the only default v1 backend",
    )
    _add_comfyui_target_argument(execute_render_request)
    execute_render_request.set_defaults(func=cmd_execute_render_request)

    comfyui_check = subparsers.add_parser(
        "comfyui-check",
        parents=[output_parent],
        help="Check which nodes and model files a ComfyUI workflow needs on a target",
    )
    comfyui_source = comfyui_check.add_mutually_exclusive_group(required=True)
    comfyui_source.add_argument("--artist-node", help="ComfyUI artist node directory or file")
    comfyui_source.add_argument("--workflow", help="ComfyUI API workflow JSON")
    comfyui_check.add_argument(
        "--output-nodes",
        nargs="*",
        help="Output node ids for --workflow; the artist node declares its own",
    )
    comfyui_check.add_argument(
        "--manifest",
        help="Runtime manifest to compare against, e.g. deploy/comfyui/manifest.yaml",
    )
    comfyui_check.add_argument(
        "--config",
        help="Use the selected comfyui target's path_style/prune settings",
    )
    _add_comfyui_target_argument(comfyui_check)
    comfyui_check.add_argument(
        "--live",
        action="store_true",
        help="Query the target's /object_info (may cold-start a serverless GPU)",
    )
    comfyui_check.add_argument(
        "--path-style",
        choices=("native", "posix"),
        default="posix",
        help="Path style when no --config is given",
    )
    comfyui_check.add_argument(
        "--no-prune",
        action="store_true",
        help="Check the full workflow instead of the output_nodes subgraph",
    )
    comfyui_check.set_defaults(func=cmd_comfyui_check)

    novelai_usage = subparsers.add_parser(
        "novelai-usage",
        parents=[output_parent],
        help="Query NovelAI account subscription status and V5 usage quota",
    )
    novelai_usage.add_argument("--token", "-t", help="NovelAI Access Token")
    novelai_usage.add_argument("--config", "-c", help="Config file path")
    novelai_usage.add_argument("--json", action="store_true", help="Output as JSON")
    novelai_usage.set_defaults(func=cmd_novelai_usage)

    inspect_node = subparsers.add_parser(
        "inspect-node",
        parents=[output_parent],
        help="Read a node file/directory",
    )
    inspect_node.add_argument("path")
    inspect_node.set_defaults(func=cmd_inspect_node)

    validate_node_tree_parser = subparsers.add_parser(
        "validate-node-tree",
        parents=[output_parent],
        help="Validate structured node YAML files under a directory",
    )
    validate_node_tree_parser.add_argument("path")
    validate_node_tree_parser.add_argument("--output", help="Write validation report JSON/YAML")
    validate_node_tree_parser.add_argument(
        "--format",
        default="auto",
        choices=("auto", "json", "yaml"),
        help="Output report file format when --output is used",
    )
    validate_node_tree_parser.set_defaults(func=cmd_validate_node_tree)

    inspect_artist = subparsers.add_parser(
        "inspect-artist",
        parents=[output_parent],
        help="Read a NovelAI artist node",
    )
    inspect_artist.add_argument("--config", required=True)
    inspect_artist.add_argument("--artist", required=True)
    inspect_artist.set_defaults(func=cmd_inspect_artist)

    config = subparsers.add_parser("config", parents=[output_parent], help="Read an app config file")
    config.add_argument("path")
    config.set_defaults(func=cmd_config)

    backend_support = subparsers.add_parser(
        "backend-support",
        parents=[output_parent],
        help="Print backend support stages and execution gate policy",
    )
    backend_support.set_defaults(func=cmd_backend_support)

    inspect_image_params = subparsers.add_parser(
        "inspect-image-params",
        parents=[output_parent],
        help="Read PNG generation parameters without legacy runtime imports",
    )
    inspect_image_params.add_argument("path")
    inspect_image_params.add_argument(
        "--normalized",
        action="store_true",
        help="Print normalized NovelAI parameters for comparison",
    )
    inspect_image_params.set_defaults(func=cmd_inspect_image_params)

    compare_render_params = subparsers.add_parser(
        "compare-render-params",
        parents=[output_parent],
        help="Compare NovelAI request/render/png parameters after normalization",
    )
    compare_render_params.add_argument("left")
    compare_render_params.add_argument("right")
    compare_render_params.add_argument(
        "--show-normalized",
        action="store_true",
        help="Include both normalized parameter trees in the output",
    )
    compare_render_params.set_defaults(func=cmd_compare_render_params)

    compare_image_result = subparsers.add_parser(
        "compare-image-result",
        parents=[output_parent],
        help="Build a legacy image vs core GenerationResult comparison report",
    )
    compare_image_result.add_argument("--legacy-image", required=True)
    compare_image_result.add_argument("--core-generation-result", required=True)
    compare_image_result.add_argument(
        "--core-image",
        help="Override the core image path; defaults to GenerationResult.images[0].path",
    )
    compare_image_result.add_argument(
        "--visual-result",
        default="pending",
        choices=("pending", "pass", "fail", "review"),
        help="Manual visual check result stored in the report",
    )
    compare_image_result.add_argument(
        "--visual-note",
        action="append",
        help="Manual visual check note; can be repeated",
    )
    compare_image_result.add_argument("--output", help="Write the report to JSON/YAML")
    compare_image_result.add_argument(
        "--format",
        default="auto",
        choices=("auto", "json", "yaml"),
        help="Output report file format when --output is used",
    )
    compare_image_result.set_defaults(func=cmd_compare_image_result)

    prompt_policy_acceptance = subparsers.add_parser(
        "verify-prompt-policy-acceptance",
        parents=[output_parent],
        help="Verify real PromptPolicyPipeline output against legacy image evidence",
    )
    prompt_policy_acceptance.add_argument("--legacy-image", required=True)
    prompt_policy_acceptance.add_argument(
        "--core-run-result",
        help="JSON/YAML output from run-prompt containing prompt_bundle and generation_result",
    )
    prompt_policy_acceptance.add_argument(
        "--core-generation-result",
        help="GenerationResult JSON/YAML when not using --core-run-result",
    )
    prompt_policy_acceptance.add_argument(
        "--prompt-bundle",
        help="PromptBundle JSON/YAML when not using --core-run-result",
    )
    prompt_policy_acceptance.add_argument(
        "--core-image",
        help="Override the core image path; defaults to GenerationResult.images[0].path",
    )
    prompt_policy_acceptance.add_argument(
        "--visual-result",
        default="pending",
        choices=("pending", "pass", "fail", "review"),
        help="Manual visual check result; pass is required for acceptance",
    )
    prompt_policy_acceptance.add_argument(
        "--visual-note",
        action="append",
        help="Manual visual check note; can be repeated",
    )
    prompt_policy_acceptance.add_argument(
        "--expected-profile",
        help="Expected PromptPolicyPipeline profile, for example balanced",
    )
    prompt_policy_acceptance.add_argument(
        "--require-policy-rule",
        action="append",
        help="Required policy rule id; can be repeated",
    )
    prompt_policy_acceptance.add_argument(
        "--expect-token",
        action="append",
        help="Token/text that must appear in the core PNG prompt; can be repeated",
    )
    prompt_policy_acceptance.add_argument(
        "--reject-token",
        action="append",
        help="Token/text that must not appear in the core PNG prompt; can be repeated",
    )
    prompt_policy_acceptance.add_argument(
        "--whitelist",
        action="append",
        help="Approved legacy-vs-core diff path with optional reason, for example $.parameters.sampler=alias",
    )
    prompt_policy_acceptance.add_argument(
        "--intentional-difference",
        action="append",
        help="Intentional legacy-vs-core diff path with optional reason",
    )
    prompt_policy_acceptance.add_argument("--output", help="Write the report to JSON/YAML")
    prompt_policy_acceptance.add_argument(
        "--format",
        default="auto",
        choices=("auto", "json", "yaml"),
        help="Output report file format when --output is used",
    )
    prompt_policy_acceptance.set_defaults(func=cmd_verify_prompt_policy_acceptance)

    create_acceptance_record = subparsers.add_parser(
        "create-acceptance-record",
        parents=[output_parent],
        help="Create an archived legacy-vs-core acceptance record",
    )
    create_acceptance_record.add_argument("--case-id", required=True)
    create_acceptance_record.add_argument("--legacy-source", required=True)
    create_acceptance_record.add_argument("--core-source", required=True)
    create_acceptance_record.add_argument("--legacy-image")
    create_acceptance_record.add_argument("--core-image")
    create_acceptance_record.add_argument("--prompt-bundle")
    create_acceptance_record.add_argument("--generation-result")
    create_acceptance_record.add_argument(
        "--oracle-kind",
        default="legacy_oracle",
        choices=("legacy_oracle", "fixture"),
        help="Acceptance source kind; use fixture only for synthetic/static mechanism tests",
    )
    create_acceptance_record.add_argument(
        "--whitelist",
        action="append",
        help="Approved diff path with optional reason, for example $.parameters.sampler=alias",
    )
    create_acceptance_record.add_argument(
        "--intentional-difference",
        action="append",
        help=(
            "Intentional core-vs-legacy diff path with optional reason, "
            "for example $.parameters.prompt=foot_detail filters face tags"
        ),
    )
    create_acceptance_record.add_argument(
        "--note",
        action="append",
        help="Human note stored in the acceptance record; can be repeated",
    )
    create_acceptance_record.add_argument("--output", help="Write the record to JSON/YAML")
    create_acceptance_record.add_argument(
        "--format",
        default="auto",
        choices=("auto", "json", "yaml"),
        help="Output file format when --output is used",
    )
    create_acceptance_record.set_defaults(func=cmd_create_acceptance_record)

    archive_acceptance = subparsers.add_parser(
        "archive-acceptance-case",
        parents=[output_parent],
        help="Copy legacy/core artifacts into a replayable acceptance case directory",
    )
    archive_acceptance.add_argument("--case-id", required=True)
    archive_acceptance.add_argument("--output-dir", required=True)
    archive_acceptance.add_argument("--legacy-source", required=True)
    archive_acceptance.add_argument("--core-source", required=True)
    archive_acceptance.add_argument("--legacy-image")
    archive_acceptance.add_argument("--core-image")
    archive_acceptance.add_argument("--prompt-bundle")
    archive_acceptance.add_argument("--generation-result")
    archive_acceptance.add_argument(
        "--oracle-kind",
        default="legacy_oracle",
        choices=("legacy_oracle", "fixture"),
        help="Acceptance source kind; use fixture only for synthetic/static mechanism tests",
    )
    archive_acceptance.add_argument(
        "--whitelist",
        action="append",
        help="Approved diff path with optional reason, for example $.parameters.sampler=alias",
    )
    archive_acceptance.add_argument(
        "--intentional-difference",
        action="append",
        help=(
            "Intentional core-vs-legacy diff path with optional reason, "
            "for example $.parameters.prompt=foot_detail filters face tags"
        ),
    )
    archive_acceptance.add_argument(
        "--note",
        action="append",
        help="Human note stored in the acceptance record; can be repeated",
    )
    archive_acceptance.add_argument(
        "--manifest",
        help="Suite manifest to create or update; defaults to output-dir\\suite.yaml",
    )
    archive_acceptance.add_argument(
        "--required-case",
        action="append",
        help="Required suite case id/prefix to add to the manifest; can be repeated",
    )
    archive_acceptance.add_argument(
        "--no-manifest",
        action="store_true",
        help="Do not create or update a suite manifest",
    )
    archive_acceptance.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing copied artifacts in the case directory",
    )
    archive_acceptance.add_argument(
        "--format",
        default="yaml",
        choices=("json", "yaml"),
        help="Acceptance record format written inside the case directory",
    )
    archive_acceptance.set_defaults(func=cmd_archive_acceptance_case)

    archive_novelai_acceptance_nodes = subparsers.add_parser(
        "archive-novelai-acceptance-nodes",
        parents=[output_parent],
        help="Build NovelAI core artifacts from nodes and archive a legacy acceptance case",
    )
    _add_node_compose_arguments(archive_novelai_acceptance_nodes)
    archive_novelai_acceptance_nodes.add_argument("--case-id", required=True)
    archive_novelai_acceptance_nodes.add_argument("--output-dir", required=True)
    archive_novelai_acceptance_nodes.add_argument("--legacy-source", required=True)
    archive_novelai_acceptance_nodes.add_argument("--legacy-image")
    archive_novelai_acceptance_nodes.add_argument("--core-image")
    archive_novelai_acceptance_nodes.add_argument("--generation-result")
    archive_novelai_acceptance_nodes.add_argument(
        "--oracle-kind",
        default="legacy_oracle",
        choices=("legacy_oracle", "fixture"),
        help="Acceptance source kind; use fixture only for synthetic/static mechanism tests",
    )
    archive_novelai_acceptance_nodes.add_argument("--artist")
    archive_novelai_acceptance_nodes.add_argument("--artist-node", help="Path to a structured artist node")
    archive_novelai_acceptance_nodes.add_argument("--config", help="Load artist nodes through this config")
    archive_novelai_acceptance_nodes.add_argument("--seed", type=int)
    archive_novelai_acceptance_nodes.add_argument("--width", type=int, default=1024)
    archive_novelai_acceptance_nodes.add_argument("--height", type=int, default=1024)
    archive_novelai_acceptance_nodes.add_argument(
        "--model",
        default="nai-diffusion-4-5-full",
    )
    archive_novelai_acceptance_nodes.add_argument(
        "--params-json",
        help="Extra NovelAI renderer params as a JSON object",
    )
    archive_novelai_acceptance_nodes.add_argument(
        "--whitelist",
        action="append",
        help="Approved diff path with optional reason, for example $.parameters.sampler=alias",
    )
    archive_novelai_acceptance_nodes.add_argument(
        "--intentional-difference",
        action="append",
        help=(
            "Intentional core-vs-legacy diff path with optional reason, "
            "for example $.parameters.prompt=foot_detail filters face tags"
        ),
    )
    archive_novelai_acceptance_nodes.add_argument(
        "--note",
        action="append",
        help="Human note stored in the acceptance record; can be repeated",
    )
    archive_novelai_acceptance_nodes.add_argument(
        "--manifest",
        help="Suite manifest to create or update; defaults to output-dir\\suite.yaml",
    )
    archive_novelai_acceptance_nodes.add_argument(
        "--required-case",
        action="append",
        help="Required suite case id/prefix to add to the manifest; can be repeated",
    )
    archive_novelai_acceptance_nodes.add_argument(
        "--no-manifest",
        action="store_true",
        help="Do not create or update a suite manifest",
    )
    archive_novelai_acceptance_nodes.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing generated core artifacts and copied archive artifacts",
    )
    archive_novelai_acceptance_nodes.add_argument(
        "--format",
        default="yaml",
        choices=("json", "yaml"),
        help="Acceptance record format written inside the case directory",
    )
    archive_novelai_acceptance_nodes.set_defaults(func=cmd_archive_novelai_acceptance_nodes)

    archive_novelai_acceptance_prompt = subparsers.add_parser(
        "archive-novelai-acceptance-prompt",
        parents=[output_parent],
        help="Build NovelAI core artifacts from a full prompt and archive a legacy acceptance case",
    )
    _add_prompt_run_arguments(archive_novelai_acceptance_prompt, output_options=False)
    archive_novelai_acceptance_prompt.add_argument("--case-id", required=True)
    archive_novelai_acceptance_prompt.add_argument("--output-dir", required=True)
    archive_novelai_acceptance_prompt.add_argument("--legacy-source", required=True)
    archive_novelai_acceptance_prompt.add_argument("--legacy-image")
    archive_novelai_acceptance_prompt.add_argument("--core-image")
    archive_novelai_acceptance_prompt.add_argument("--generation-result")
    archive_novelai_acceptance_prompt.add_argument(
        "--oracle-kind",
        default="legacy_oracle",
        choices=("legacy_oracle", "fixture"),
        help="Acceptance source kind; use fixture only for synthetic/static mechanism tests",
    )
    archive_novelai_acceptance_prompt.add_argument(
        "--config",
        help="Load artist nodes through this config",
    )
    archive_novelai_acceptance_prompt.add_argument(
        "--whitelist",
        action="append",
        help="Approved diff path with optional reason, for example $.parameters.sampler=alias",
    )
    archive_novelai_acceptance_prompt.add_argument(
        "--intentional-difference",
        action="append",
        help=(
            "Intentional core-vs-legacy diff path with optional reason, "
            "for example $.parameters.prompt=agent prompt wording"
        ),
    )
    archive_novelai_acceptance_prompt.add_argument(
        "--note",
        action="append",
        help="Human note stored in the acceptance record; can be repeated",
    )
    archive_novelai_acceptance_prompt.add_argument(
        "--manifest",
        help="Suite manifest to create or update; defaults to output-dir\\suite.yaml",
    )
    archive_novelai_acceptance_prompt.add_argument(
        "--required-case",
        action="append",
        help="Required suite case id/prefix to add to the manifest; can be repeated",
    )
    archive_novelai_acceptance_prompt.add_argument(
        "--no-manifest",
        action="store_true",
        help="Do not create or update a suite manifest",
    )
    archive_novelai_acceptance_prompt.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing generated core artifacts and copied archive artifacts",
    )
    archive_novelai_acceptance_prompt.add_argument(
        "--format",
        default="yaml",
        choices=("json", "yaml"),
        help="Acceptance record format written inside the case directory",
    )
    archive_novelai_acceptance_prompt.set_defaults(func=cmd_archive_novelai_acceptance_prompt)

    verify_acceptance = subparsers.add_parser(
        "verify-acceptance-record",
        parents=[output_parent],
        help="Recompute an archived acceptance record and fail on unapproved diffs",
    )
    verify_acceptance.add_argument("record")
    verify_acceptance.set_defaults(func=cmd_verify_acceptance_record)

    verify_acceptance_suite_parser = subparsers.add_parser(
        "verify-acceptance-suite",
        parents=[output_parent],
        help="Verify a directory or manifest of acceptance records",
    )
    verify_acceptance_suite_parser.add_argument(
        "path",
        help="Acceptance record, suite manifest, or directory containing records",
    )
    verify_acceptance_suite_parser.add_argument(
        "--required-case",
        action="append",
        help="Required case id or prefix; can be repeated",
    )
    verify_acceptance_suite_parser.add_argument(
        "--require-minimum-set",
        action="store_true",
        help="Require the documented minimum legacy regression cases",
    )
    verify_acceptance_suite_parser.add_argument(
        "--require-legacy-oracle",
        action="store_true",
        help="Fail unless the suite contains at least one real legacy_oracle record",
    )
    verify_acceptance_suite_parser.add_argument(
        "--require-legacy-evidence",
        action="store_true",
        help=(
            "Fail unless the suite contains legacy_oracle records and every legacy_oracle "
            "record has legacy/core image evidence, GenerationResult evidence, and "
            "PromptBundle contract evidence"
        ),
    )
    verify_acceptance_suite_parser.set_defaults(func=cmd_verify_acceptance_suite)

    verify_core = subparsers.add_parser(
        "verify-core",
        parents=[output_parent],
        help="Run the local no-network core verification gate",
    )
    verify_core.add_argument(
        "--cwd",
        default=".",
        help="Repository root to run verification commands from",
    )
    verify_core.add_argument(
        "--dry-run",
        action="store_true",
        help="Only print the verification commands without executing them",
    )
    verify_core.set_defaults(func=cmd_verify_core)

    return parser


def _add_node_compose_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--character", help="Path to a character node")
    parser.add_argument("--action", help="Path to an action node")
    parser.add_argument("--background", help="Path to a background node")
    parser.add_argument(
        "--node",
        action="append",
        default=[],
        help="Generic node input as role:path; can be repeated",
    )
    parser.add_argument("--extra-prompt", help="Additional positive prompt text")
    parser.add_argument("--negative")
    parser.add_argument("--character-scope", help="Override character_scope for node composition")
    parser.add_argument("--body-scope", help="Compatibility alias for --character-scope")
    _add_prompt_policy_arguments(parser)


def _add_comfyui_target_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--comfyui-target",
        help=(
            "Use this comfyui.targets entry; overrides comfyui.default_target and "
            f"{COMFYUI_TARGET_ENV}"
        ),
    )


def _add_prompt_run_arguments(
    parser: argparse.ArgumentParser,
    *,
    output_options: bool,
    prompt_required: bool = True,
    agent_options: bool = False,
) -> None:
    if agent_options:
        parser.add_argument(
            "--composer",
            default="full",
            choices=("full", "agent"),
            help="Prompt composition mode; agent mode reads nodes and prompt cache",
        )
    parser.add_argument("--backend", default="novelai", choices=RENDER_BACKENDS)
    prompt_group = parser.add_mutually_exclusive_group(required=prompt_required)
    prompt_group.add_argument("--prompt", help="Full character + action prompt / tags string")
    prompt_group.add_argument("--prompt-file", help="Read prompt from a UTF-8 text file")
    if agent_options:
        parser.add_argument("--character", help="Path to a character node when --composer agent")
        parser.add_argument("--action", help="Path to an action node when --composer agent")
        parser.add_argument("--background", help="Path to a background node when --composer agent")
        parser.add_argument("--extra-prompt", help="Additional positive prompt text for agent task")
        parser.add_argument("--character-scope", help="Override character_scope for agent composition")
        parser.add_argument("--body-scope", help="Compatibility alias for --character-scope")
        parser.add_argument(
            "--agent-instruction",
            dest="agent_instruction",
            action="append",
            help="Additional instruction for the external agent task; can be repeated",
        )
        parser.add_argument(
            "--instruction",
            action="append",
            help="Deprecated alias for --agent-instruction; can be repeated",
        )
        parser.add_argument(
            "--agent-model",
            help="External agent model/version identifier included in the prompt cache key",
        )
        parser.add_argument("--agent-result", help="Path to agent result JSON")
        parser.add_argument("--cache-dir", help="PromptBundle cache directory")
    parser.add_argument(
        "--node",
        action="append",
        default=[],
        help="Generic node input as role:path; can be repeated",
    )
    parser.add_argument("--negative")
    parser.add_argument("--nt", type=int, default=3, help="Number of images/samples")
    parser.add_argument("--artist", help="Artist preset/ref under design/鐢婚")
    parser.add_argument("--artist-node", help="Path to a structured artist node")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--width", type=int, default=1024)
    parser.add_argument("--height", type=int, default=1024)
    parser.add_argument("--model", default="nai-diffusion-4-5-full")
    parser.add_argument("--params-json", help="Extra NovelAI renderer params as a JSON object")
    _add_prompt_policy_arguments(parser)
    if output_options:
        parser.add_argument("--output-dir", help="Override output directory")
        parser.add_argument(
            "--format",
            default="png",
            choices=("png", "jpg", "webp"),
            help="Output image format when NovelAI returns files without an extension",
        )


def _add_prompt_policy_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--prompt-policy-profile",
        choices=("off", "normalize_only", "balanced", "strict", "legacy_compat"),
        help="Enable PromptPolicyPipeline with the selected profile",
    )
    parser.add_argument(
        "--prompt-policy-output-style",
        default="underscore",
        choices=("underscore", "preserve"),
        help="PromptPolicyPipeline output tag style when enabled",
    )
    parser.add_argument(
        "--prompt-policy-rule",
        action="append",
        default=[],
        help="Force-enable one prompt policy rule; can be repeated",
    )
    parser.add_argument(
        "--no-prompt-policy-rule",
        action="append",
        default=[],
        help="Disable one prompt policy rule; can be repeated",
    )


def _add_novelai_render_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--nt", type=int, default=3, help="Number of images/samples")
    parser.add_argument("--artist", help="Artist preset/ref under design/鐢婚")
    parser.add_argument("--artist-node", help="Path to a structured artist node")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--width", type=int, default=1024)
    parser.add_argument("--height", type=int, default=1024)
    parser.add_argument("--model", default="nai-diffusion-4-5-full")
    parser.add_argument("--params-json", help="Extra NovelAI renderer params as a JSON object")
    parser.add_argument("--output-dir", help="Override output directory")
    parser.add_argument(
        "--format",
        default="png",
        choices=("png", "jpg", "webp"),
        help="Output image format when NovelAI returns files without an extension",
    )

def _add_api_request_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("request", help="JSON request file")
    parser.add_argument("--output", help="Write API response JSON/YAML to this path")
    parser.add_argument(
        "--format",
        default="auto",
        choices=("auto", "json", "yaml"),
        help="Output file format when --output is used",
    )


def _add_agent_arguments(parser: argparse.ArgumentParser, *, result: bool) -> None:
    parser.add_argument(
        "--agent-instruction",
        dest="agent_instruction",
        action="append",
        help="Additional instruction for the external agent task; can be repeated",
    )
    parser.add_argument(
        "--instruction",
        action="append",
        help="Deprecated alias for --agent-instruction; can be repeated",
    )
    parser.add_argument(
        "--agent-model",
        help="External agent model/version identifier included in the prompt cache key",
    )
    if result:
        parser.add_argument("--agent-result", help="Path to agent result JSON")
        parser.add_argument("--cache-dir", help="PromptBundle cache directory")


def _use_utf8_stdio() -> None:
    """输出统一用 UTF-8：Windows 上输出被管道接走时 Python 默认用 GBK，Agent 按 UTF-8 读就是乱码。
    设了 PYTHONIOENCODING 时尊重它。"""
    if os.environ.get("PYTHONIOENCODING"):
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None or (getattr(stream, "encoding", "") or "").lower().replace("-", "") == "utf8":
            continue
        try:
            reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            continue


def main(argv: list[str] | None = None) -> int:
    _use_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(getattr(args, "log_level", None))
    if not hasattr(args, "func"):
        parser.print_help()
        return 1
    logger.trace("cli command selected command=%s", getattr(args, "command", None))
    return args.func(args)
