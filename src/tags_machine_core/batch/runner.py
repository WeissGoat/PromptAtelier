from __future__ import annotations

import inspect
import logging
import random
import time
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tags_machine_core.config import AppConfig
from tags_machine_core.error_classification import (
    fatal_generation_error_reason,
    is_fatal_generation_error,
    transport_retries_exhausted,
)
from tags_machine_core.logging_config import emit_console_record, get_logger

from .archive import BatchArchive
from .action_group_state import ActionGroupRunTracker
from .executor import BatchExecutionResult, BatchExecutor
from .manifest import (
    append_manifest_entry,
    manifest_entry_for_task,
    task_already_succeeded,
    write_initial_manifest,
)
from .models import ArchiveConfig, BatchTask, ReportConfig, RunConfig
from .report import write_report


logger = get_logger(__name__)


def _emit_progress(message: str, *, level: str = "info") -> None:
    # 批量真实出图经常需要长时间运行；这里复用统一 formatter 输出到 stderr，
    # 保留时间、颜色、文件和行号，同时不污染 stdout 的 JSON 结果。
    frame = inspect.currentframe()
    caller = frame.f_back if frame else None
    lineno = caller.f_lineno if caller else 0
    del frame
    emit_console_record(
        level=_progress_level(level),
        logger_name=__name__,
        pathname=__file__,
        lineno=lineno,
        message=message,
    )


def _progress_level(level: str) -> int:
    mapping = {
        "trace": 5,
        "info": logging.INFO,
        "warning": logging.WARNING,
        "error": logging.ERROR,
    }
    return mapping.get(level.lower(), 20)


class BatchRunner:
    def __init__(
        self,
        *,
        executor: BatchExecutor | None = None,
        archive: BatchArchive | None = None,
    ):
        self.executor = executor or BatchExecutor()
        self.archive = archive or BatchArchive()

    def run_tasks(
        self,
        *,
        run_dir: str | Path,
        tasks: list[BatchTask],
        config: AppConfig,
        run_config: RunConfig | None = None,
        archive_config: ArchiveConfig | None = None,
        report_config: ReportConfig | None = None,
        limit: int | None = None,
        policy_relative_to: str | Path | None = None,
    ) -> dict[str, Any]:
        run_config = run_config or RunConfig()
        archive_config = archive_config or ArchiveConfig()
        report_config = report_config or ReportConfig()
        self.archive = BatchArchive(archive_config)
        configure_runtime = getattr(self.executor, "configure_runtime", None)
        if callable(configure_runtime):
            configure_runtime(config, policy_relative_to=policy_relative_to)
        effective_config = _config_for_runner(config, run_config)

        root = Path(run_dir)
        if run_config.fresh and root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True, exist_ok=True)
        action_group_tracker = ActionGroupRunTracker(root)
        if not (run_config.resume and (root / "manifest.jsonl").exists()):
            write_initial_manifest(root, tasks)
        logger.info(
            "batch run started run_dir=%s task_count=%s limit=%s resume=%s max_images=%s execution_mode=%s",
            root,
            len(tasks),
            limit,
            run_config.resume,
            run_config.max_images,
            run_config.execution_mode,
        )
        _emit_progress(
            "[batch] started "
            f"run_dir={root} task_count={len(tasks)} limit={limit or 'all'} "
            f"resume={run_config.resume} fresh={run_config.fresh} mode={run_config.execution_mode}"
        )

        entries: list[dict[str, Any]] = []
        image_budget = run_config.max_images
        selected = tasks[:limit] if limit is not None else tasks
        total_selected = len(selected)
        consecutive_failures = 0
        consecutive_transient_failures = 0
        stopped_reason: str | None = None
        break_cfg = run_config.periodic_break
        cooldown_cfg = run_config.failure_cooldown
        tasks_since_break = 0
        segment_started_at = time.monotonic()
        next_break_after = (
            random.randint(break_cfg.every_tasks_min, break_cfg.every_tasks_max)
            if break_cfg.enabled
            else None
        )
        next_break_after_seconds = (
            random.uniform(
                break_cfg.every_minutes_min * 60.0,
                break_cfg.every_minutes_max * 60.0,
            )
            if (
                break_cfg.enabled
                and break_cfg.every_minutes_min is not None
                and break_cfg.every_minutes_max is not None
            )
            else None
        )
        breaks_since_long = 0
        next_long_break_at = (
            random.randint(
                break_cfg.long_break_every_breaks_min,
                break_cfg.long_break_every_breaks_max,
            )
            if (break_cfg.enabled and break_cfg.long_break_enabled)
            else None
        )
        for position, planned_task in enumerate(selected, start=1):
            if image_budget is not None and image_budget <= 0:
                break
            task = _resume_task_snapshot(planned_task) if run_config.resume else planned_task
            action_group_tracker.start_task(task)
            if run_config.resume and task_already_succeeded(task):
                entry = self._record_skipped(run_dir=root, task=task)
                entries.append(entry)
                logger.info("batch task skipped task_id=%s source=%s", task.id, _source_log(task))
                _emit_progress(
                    "[batch] task "
                    f"{position}/{total_selected} skipped task_id={task.id} {_source_text(task)}"
                )
                continue

            run_task = _task_with_image_budget(task, image_budget)
            self.archive.write_task(run_task)
            logger.info(
                "batch task started index=%s/%s task_id=%s composer=%s source=%s resolution=%s nt=%s seed=%s",
                position,
                total_selected,
                run_task.id,
                run_task.composer,
                _source_log(run_task),
                run_task.render.resolution,
                run_task.render.nt,
                run_task.render.seed,
            )
            _emit_progress(
                "[batch] task "
                f"{position}/{total_selected} started task_id={run_task.id} "
                f"{_source_text(run_task)} "
                f"artist={run_task.render.artist or '-'} "
                f"resolution={_resolution_text(run_task)}"
            )
            result = self._execute_with_retry(
                root=root,
                task=run_task,
                config=effective_config,
                run_config=run_config,
            )
            entries.append(result)
            progress_level = "error" if result["status"] == "failed" else "info"
            _emit_progress(
                "[batch] task "
                f"{position}/{total_selected} {result['status']} task_id={run_task.id} "
                f"{_source_text(run_task)} "
                f"attempt={result['attempt']} images={len(result.get('image_paths') or [])}"
                + (f" error={result['error']}" if result.get("error") else ""),
                level=progress_level,
            )
            if result["status"] == "succeeded":
                consecutive_failures = 0
                consecutive_transient_failures = 0
                if image_budget is not None:
                    image_budget -= max(1, len(result.get("image_paths") or []))
                if next_break_after is not None:
                    tasks_since_break += 1
                    has_more_tasks = position < total_selected and (image_budget is None or image_budget > 0)
                    active_seconds = max(0.0, time.monotonic() - segment_started_at)
                    hit_tasks = tasks_since_break >= next_break_after
                    hit_time = (
                        next_break_after_seconds is not None
                        and active_seconds >= next_break_after_seconds
                    )
                    if has_more_tasks and (hit_tasks or hit_time):
                        trigger = "both" if (hit_tasks and hit_time) else ("tasks" if hit_tasks else "time")
                        breaks_since_long += 1
                        is_long_break = (
                            next_long_break_at is not None
                            and breaks_since_long >= next_long_break_at
                        )
                        if is_long_break:
                            break_kind = "long"
                            pause_seconds = random.uniform(
                                break_cfg.long_break_seconds_min,
                                break_cfg.long_break_seconds_max,
                            )
                            breaks_since_long = 0
                            next_long_break_at = random.randint(
                                break_cfg.long_break_every_breaks_min,
                                break_cfg.long_break_every_breaks_max,
                            )
                        else:
                            break_kind = "short"
                            pause_seconds = random.uniform(
                                break_cfg.pause_seconds_min,
                                break_cfg.pause_seconds_max,
                            )
                        logger.info(
                            "batch periodic break triggered kind=%s trigger=%s completed_since_break=%s active_minutes=%.1f pause_seconds=%.1f",
                            break_kind,
                            trigger,
                            tasks_since_break,
                            active_seconds / 60.0,
                            pause_seconds,
                        )
                        _emit_progress(
                            f"[batch] periodic_break kind={break_kind} trigger={trigger} "
                            f"completed_since_break={tasks_since_break} "
                            f"active_minutes={active_seconds / 60.0:.1f} "
                            f"pause_seconds={pause_seconds:.1f}"
                        )
                        if pause_seconds > 0:
                            time.sleep(pause_seconds)
                        tasks_since_break = 0
                        segment_started_at = time.monotonic()
                        next_break_after = random.randint(
                            break_cfg.every_tasks_min,
                            break_cfg.every_tasks_max,
                        )
                        if (
                            break_cfg.every_minutes_min is not None
                            and break_cfg.every_minutes_max is not None
                        ):
                            next_break_after_seconds = random.uniform(
                                break_cfg.every_minutes_min * 60.0,
                                break_cfg.every_minutes_max * 60.0,
                            )
            if result["status"] == "failed":
                consecutive_failures += 1
                if run_config.stop_on_error:
                    logger.warning(
                        "batch stopped on failed task task_id=%s source=%s",
                        result["task_id"],
                        _source_log(run_task),
                    )
                    _emit_progress(f"[batch] stopped_on_error task_id={result['task_id']}", level="warning")
                    stopped_reason = "stop_on_error"
                    break
                if run_config.stop_on_fatal_error:
                    fatal_reason = fatal_generation_error_reason(result.get("error"))
                    if fatal_reason:
                        logger.error(
                            "batch circuit breaker tripped on fatal error task_id=%s reason=%s source=%s",
                            result["task_id"],
                            fatal_reason,
                            _source_log(run_task),
                        )
                        _emit_progress(
                            f"[batch] circuit_breaker fatal_error task_id={result['task_id']} reason={fatal_reason}",
                            level="error",
                        )
                        stopped_reason = f"fatal_error: {fatal_reason}"
                        break
                if (
                    run_config.max_consecutive_failures is not None
                    and consecutive_failures >= run_config.max_consecutive_failures
                ):
                    logger.error(
                        "batch circuit breaker tripped on consecutive failures count=%s task_id=%s source=%s",
                        consecutive_failures,
                        result["task_id"],
                        _source_log(run_task),
                    )
                    _emit_progress(
                        f"[batch] circuit_breaker max_consecutive_failures={consecutive_failures} task_id={result['task_id']}",
                        level="error",
                    )
                    stopped_reason = f"max_consecutive_failures ({consecutive_failures})"
                    break
                if cooldown_cfg.enabled and _is_transient_error_text(
                    result.get("error"), run_config.retry.retry_on
                ):
                    consecutive_transient_failures += 1
                    has_more_tasks = position < total_selected and (
                        image_budget is None or image_budget > 0
                    )
                    if has_more_tasks:
                        base_cd = _retry_delay(
                            cooldown_cfg.backoff_seconds, consecutive_transient_failures
                        )
                        cd_jitter = (
                            random.uniform(0.0, cooldown_cfg.jitter_seconds)
                            if cooldown_cfg.jitter_seconds > 0
                            else 0.0
                        )
                        sleep_seconds = base_cd + cd_jitter
                        logger.warning(
                            "batch failure cooldown consecutive_transient=%s sleep_seconds=%.1f task_id=%s",
                            consecutive_transient_failures,
                            sleep_seconds,
                            result["task_id"],
                        )
                        _emit_progress(
                            f"[batch] failure_cooldown consecutive_transient={consecutive_transient_failures} "
                            f"sleep_seconds={sleep_seconds:.1f} task_id={result['task_id']}",
                            level="warning",
                        )
                        if sleep_seconds > 0:
                            time.sleep(sleep_seconds)
                            segment_started_at = time.monotonic()
                else:
                    consecutive_transient_failures = 0

        action_group_summary = action_group_tracker.reconcile(selected, entries)
        _log_action_group_summary(entries)
        report = write_report(
            root,
            entries,
            markdown=report_config.markdown,
            json_report=report_config.json_report,
            include_prompt_preview=report_config.include_prompt_preview,
            include_png_params_summary=report_config.include_png_params_summary,
            visual_check_template=report_config.visual_check_template,
            action_group_summary=action_group_summary,
        )
        logger.info("batch report written run_dir=%s counts=%s", root, report["counts"])
        _emit_progress(f"[batch] completed run_dir={root} counts={report['counts']}")
        payload: dict[str, Any] = {"run_dir": str(root), "counts": report["counts"], "entries": entries}
        if stopped_reason is not None:
            payload["stopped_reason"] = stopped_reason
        return payload

    def _execute_with_retry(
        self,
        *,
        root: Path,
        task: BatchTask,
        config: AppConfig,
        run_config: RunConfig,
    ) -> dict[str, Any]:
        max_attempts = run_config.retry.max_attempts
        retry_records: list[dict[str, Any]] = []
        attempt = 1

        def record_attempt() -> None:
            self.archive.write_status(task, status="running", attempt=attempt)
            append_manifest_entry(
                root,
                manifest_entry_for_task(
                    run_dir=root,
                    task=task,
                    status="running",
                    attempt=attempt,
                ),
            )

        def schedule_retry(exc: Exception) -> bool:
            nonlocal attempt
            if attempt >= max_attempts or not _retryable(exc, run_config.retry.retry_on):
                return False
            base_delay = _retry_delay(run_config.retry.backoff_seconds, attempt)
            jitter = (
                random.uniform(0.0, run_config.retry.jitter_seconds)
                if run_config.retry.jitter_seconds > 0
                else 0.0
            )
            delay = round(base_delay + jitter, 2)
            retry_records.append(
                {"attempt": attempt, "error": str(exc), "retryable": True, "delay_seconds": delay}
            )
            logger.warning(
                "batch task retry scheduled task_id=%s attempt=%s/%s delay=%s source=%s error=%s",
                task.id, attempt, max_attempts, delay, _source_log(task), exc,
            )
            _emit_progress(
                f"[batch] retry_scheduled task_id={task.id} attempt={attempt}/{max_attempts} "
                f"delay={delay:.1f}s error={str(exc)[:140]}",
                level="warning",
            )
            self.archive.write_status(
                task, status="running", attempt=attempt,
                warning=f"retry scheduled after error: {exc}",
            )
            time.sleep(delay)
            attempt += 1
            record_attempt()
            return True

        record_attempt()
        output_dir = Path(task.output.output_dir or task.render.output_dir or task.output.task_dir)
        result = None
        while True:
            try:
                if result is None:
                    result = _execute_task(
                        self.executor,
                        task,
                        config=config,
                        output_dir=output_dir,
                        mock=run_config.execution_mode == "mock",
                        retry_sample=schedule_retry,
                    )
                entry = self._handle_execution_result(
                    root=root,
                    task=task,
                    attempt=attempt,
                    result=result,
                )
                if retry_records:
                    entry["retry_records"] = retry_records
                return entry
            except Exception as exc:
                if schedule_retry(exc):
                    continue
                retry_records.append({"attempt": attempt, "error": str(exc), "retryable": False})
                logger.error(
                    "batch task failed after retry task_id=%s attempt=%s/%s source=%s error=%s",
                    task.id, attempt, max_attempts, _source_log(task), exc,
                )
                entry = self._record(
                    run_dir=root,
                    task=task,
                    status="failed",
                    attempt=attempt,
                    image_paths=[] if result is None else result.image_paths,
                    error=str(exc),
                )
                entry["retry_records"] = retry_records
                return entry

    def _handle_execution_result(
        self,
        *,
        root: Path,
        task: BatchTask,
        attempt: int,
        result: BatchExecutionResult,
    ) -> dict[str, Any]:
        if result.status == "requires_agent":
            self.archive.write_agent_task(run_dir=root, task=task, value=result.agent_task)
            logger.info("batch task requires_agent task_id=%s source=%s", task.id, _source_log(task))
            return self._record(
                run_dir=root,
                task=task,
                status="requires_agent",
                attempt=attempt,
                image_paths=[],
                error=None,
            )
        if result.status != "succeeded":
            logger.error(
                "batch task failed task_id=%s source=%s error=%s",
                task.id,
                _source_log(task),
                result.error,
            )
            return self._record(
                run_dir=root,
                task=task,
                status="failed",
                attempt=attempt,
                image_paths=[],
                error=result.error or f"unexpected status: {result.status}",
            )
        if result.prompt_bundle is None or result.render_request is None or result.generation_result is None:
            logger.error(
                "batch task failed incomplete artifacts task_id=%s source=%s",
                task.id,
                _source_log(task),
            )
            return self._record(
                run_dir=root,
                task=task,
                status="failed",
                attempt=attempt,
                image_paths=[],
                error="executor returned incomplete success artifacts",
            )
        if not result.generation_result.png_info:
            logger.error(
                "batch task failed missing png_info task_id=%s source=%s",
                task.id,
                _source_log(task),
            )
            return self._record(
                run_dir=root,
                task=task,
                status="failed",
                attempt=attempt,
                image_paths=result.image_paths,
                error="executor returned success without PNG parameter evidence",
            )
        archived_generation = self.archive.archive_success(
            task=task,
            prompt_bundle=result.prompt_bundle,
            render_request=result.render_request,
            generation_result=result.generation_result,
        )
        entry = self._record(
            run_dir=root,
            task=task,
            status="succeeded",
            attempt=attempt,
            image_paths=[str(image.path) for image in archived_generation.images],
            error=None,
        )
        entry["prompt_preview"] = result.render_request.prompt[:300]
        entry["png_params_summary"] = {
            "image_count": len(archived_generation.png_info.get("images", [])),
            "has_png_info": bool(archived_generation.png_info),
        }
        logger.info(
            "batch task succeeded task_id=%s image_count=%s images=%s source=%s",
            task.id,
            len(entry["image_paths"]),
            entry["image_paths"],
            _source_log(task),
        )
        return entry

    def _record(
        self,
        *,
        run_dir: Path,
        task: BatchTask,
        status: str,
        attempt: int,
        image_paths: list[str],
        error: str | None,
    ) -> dict[str, Any]:
        self.archive.write_status(
            task,
            status=status,  # type: ignore[arg-type]
            attempt=attempt,
            image_paths=image_paths,
            error=error,
        )
        append_manifest_entry(
            run_dir,
            manifest_entry_for_task(
                run_dir=run_dir,
                task=task,
                status=status,  # type: ignore[arg-type]
                attempt=attempt,
                image_paths=image_paths,
                error=error,
            ),
        )
        return {
            "task_id": task.id,
            "status": status,
            "attempt": attempt,
            "task_dir": task.output.task_dir,
            "image_paths": image_paths,
            "error": error,
            "source": task.source,
        }

    def _record_skipped(self, *, run_dir: Path, task: BatchTask) -> dict[str, Any]:
        image_paths: list[str] = []
        status_path = Path(task.output.task_dir) / "status.json"
        if status_path.exists():
            try:
                data = json.loads(status_path.read_text(encoding="utf-8"))
                image_paths = [str(item) for item in data.get("image_paths") or []]
            except json.JSONDecodeError:
                image_paths = []
        return {
            "task_id": task.id,
            "status": "skipped",
            "attempt": 0,
            "task_dir": task.output.task_dir,
            "image_paths": image_paths,
            "error": None,
            "source": task.source,
        }


def _task_with_image_budget(task: BatchTask, image_budget: int | None) -> BatchTask:
    if image_budget is None or image_budget >= task.render.nt:
        return task
    return task.model_copy(
        deep=True,
        update={"render": task.render.model_copy(update={"nt": max(1, image_budget)})},
    )


def _execute_task(
    executor,
    task: BatchTask,
    *,
    config: AppConfig,
    output_dir: Path,
    mock: bool,
    retry_sample: Callable[[Exception], bool],
) -> BatchExecutionResult:
    parameters = inspect.signature(executor.execute).parameters
    options: dict[str, Any] = {}
    if "mock" in parameters:
        options["mock"] = mock
    if "retry_sample" in parameters:
        options["retry_sample"] = retry_sample
    return executor.execute(task, config=config, output_dir=output_dir, **options)


def _resume_task_snapshot(task: BatchTask) -> BatchTask:
    task_path = Path(task.output.task_dir) / "task.json"
    if not task_path.exists():
        return task
    try:
        return BatchTask.model_validate(json.loads(task_path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, ValueError):
        return task


def _is_transient_error_text(error: Any, retry_on: list[str]) -> bool:
    text = str(error or "").lower()
    if not text or fatal_generation_error_reason(text):
        return False
    return any(str(item).lower() in text for item in retry_on)


def _retryable(exc: Exception, retry_on: list[str]) -> bool:
    if is_fatal_generation_error(exc):
        return False
    if transport_retries_exhausted(exc):
        return False
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(str(item).lower() in text for item in retry_on)


def _retry_delay(values: list[float], attempt: int) -> float:
    if not values:
        return 0
    return values[min(attempt - 1, len(values) - 1)]


def _config_for_runner(config: AppConfig, run_config: RunConfig) -> AppConfig:
    effective = _config_with_timeout(config, run_config.retry.timeout_seconds)
    novelai_updates: dict[str, Any] = {}
    # BatchRunner 自己负责任务级重试时，关闭 NovelAI 传输层重复重试，避免 3×3 乘法轰炸。
    if run_config.retry.max_attempts > 1 and effective.novelai.retry > 1:
        novelai_updates["retry"] = 1
    if run_config.novelai_request_interval is not None:
        novelai_updates["request_interval"] = float(run_config.novelai_request_interval)
    if run_config.novelai_request_jitter is not None:
        novelai_updates["request_jitter"] = float(run_config.novelai_request_jitter)
    if novelai_updates:
        effective = effective.model_copy(
            deep=True,
            update={"novelai": effective.novelai.model_copy(update=novelai_updates)},
        )
    return effective


def _config_with_timeout(config: AppConfig, timeout_seconds: float | None) -> AppConfig:
    if timeout_seconds is None:
        return config
    timeout = max(1, int(timeout_seconds))
    return config.model_copy(
        deep=True,
        update={
            "novelai": config.novelai.model_copy(update={"timeout": timeout}),
            "comfyui": config.comfyui.with_timeout(timeout),
            "sd": config.sd.model_copy(update={"timeout": timeout}),
        },
    )


def _source_log(task: BatchTask) -> dict[str, Any]:
    source = task.source or {}
    return {
        "character": _basename(source.get("character")),
        "action_group": source.get("action_group"),
        "action": _basename(source.get("action")),
        "artist": source.get("artist") or task.render.artist,
    }


def _resolution_text(task: BatchTask) -> str:
    """按预设选尺寸时（宽高由渲染层按画风决定）显示选择，固定宽高时显示宽高。"""
    size = task.render.params.get("size")
    if size and size != "custom":
        return str(size)
    return f"{task.render.width}x{task.render.height}"


def _source_text(task: BatchTask) -> str:
    source = _source_log(task)
    parts = [
        f"character={source['character'] or '-'}",
        f"group={source['action_group'] or '-'}",
        f"action={source['action'] or '-'}",
    ]
    return " ".join(parts)


def _basename(value: Any) -> Any:
    if value is None:
        return None
    return Path(str(value)).name


def _log_action_group_summary(entries: list[dict[str, Any]]) -> None:
    grouped: dict[tuple[str, str], dict[str, int]] = {}
    for entry in entries:
        source = entry.get("source") or {}
        group = source.get("action_group")
        character = source.get("character")
        if not group or not character:
            continue
        key = (_basename(character), str(group))
        counts = grouped.setdefault(key, {"succeeded": 0, "failed": 0, "other": 0})
        status = str(entry.get("status") or "unknown")
        if status == "succeeded":
            counts["succeeded"] += 1
        elif status == "failed":
            counts["failed"] += 1
        else:
            counts["other"] += 1
    for (character, group), counts in grouped.items():
        logger.info(
            "action group completed character=%s group=%s succeeded=%s failed=%s other=%s",
            character,
            group,
            counts["succeeded"],
            counts["failed"],
            counts["other"],
        )
