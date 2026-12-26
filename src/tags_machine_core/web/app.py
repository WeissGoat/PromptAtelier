from __future__ import annotations

from contextlib import nullcontext
import os
from pathlib import Path
from typing import Any, Mapping

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from tags_machine_core.compose_contracts.history import ContractHistory
from tags_machine_core.clients import sanitize_proxy_env
from tags_machine_core.contracts import FixedRetryPolicy, GenerationResult, RenderRequest
from tags_machine_core.compose_contracts import ContractService
from tags_machine_core.config import build_prompt_policy_provider, contract_root, load_config
from tags_machine_core.execution import execute_render_request
from tags_machine_core.llm import LLMClient
from tags_machine_core.services import GenerationJsonApi
from tags_machine_core.services.generation_service import GenerationService
from tags_machine_core.services.generation_reuse import GenerationReuse
from tags_machine_core.services.json_api import GenerationExecutor
from tags_machine_core.style_lab import StyleLabService, WorkspaceStore

from .errors import ApiError, api_error_handler
from .routes import (
    comfyui,
    compare,
    compose,
    contracts,
    generate,
    health,
    image_meta,
    jobs,
    node_pools,
    nodes,
    novelai,
    results,
    style_lab,
    style_lab_workflow,
)
from .services.comfyui_targets import ComfyUITargetService
from .services.compare_v2 import (
    COMPARE_BATCH_JOB,
    COMPARE_V2_ROOT,
    CompareV2Store,
    recover_interrupted_compare_batch,
)
from .services.generate_batch import GENERATE_BATCH_JOB, recover_interrupted_batch
from .services.job_manager import JobManager, JobRecord
from .services.node_workspace import NodeWorkspace
from .services.novelai_tokens import NovelAITokenStore
from .services.output_history import OutputHistory
from .services.history_compare_import import HistoryCompareImport
from .services.node_pool_service import NodePoolService
from .services.node_save_preview_store import NodeSavePreviewStore
from .services.result_index import ResultIndex


DEFAULT_LOCAL_CONFIG = Path("configs/local.yaml")
DEFAULT_EXAMPLE_CONFIG = Path("configs/local.example.yaml")
CONFIG_ENV_VAR = "TAGS_MACHINE_CONFIG"
STATIC_DIR_ENV_VAR = "PROMPTATELIER_STATIC_DIR"


def resolve_web_config_path(config_path: str | Path | None = None) -> Path:
    """解析 Web 默认配置路径：显式参数 > 环境变量 > 本地配置 > 示例配置。"""
    if config_path:
        return Path(config_path)
    env_path = os.environ.get(CONFIG_ENV_VAR)
    if env_path:
        return Path(env_path)
    if DEFAULT_LOCAL_CONFIG.exists():
        return DEFAULT_LOCAL_CONFIG
    return DEFAULT_EXAMPLE_CONFIG


def create_app(
    *,
    job_manager: JobManager | None = None,
    node_workspace: NodeWorkspace | None = None,
    result_index: ResultIndex | None = None,
    generation_executor: GenerationExecutor | None = None,
    config_path: str | Path | None = None,
    llm_client: LLMClient | None = None,
    style_lab_dir: str | Path = Path("runtime") / "stylelab",
    compare_v2_dir: str | Path | None = None,
    static_dir: str | Path | None = None,
    novelai_token_store: NovelAITokenStore | None = None,
) -> FastAPI:
    sanitize_proxy_env()
    resolved_config_path = resolve_web_config_path(config_path)
    config = load_config(resolved_config_path)
    design_root = node_workspace.design_root if node_workspace else config.legacy.design_root
    if design_root:
        from tags_machine_core.background_views import sync
        sync(Path(design_root) / "背景")
    app = FastAPI(title="PromptAtelier Web Console", version="0.1.0")
    web_data_dir = Path(config.runtime.output_dir) / ".web"

    def _recover_job(job: JobRecord) -> None:
        if job.name == COMPARE_BATCH_JOB:
            recover_interrupted_compare_batch(job)
        else:
            recover_interrupted_batch(job)

    app.state.job_manager = job_manager or JobManager(
        persist_dir=web_data_dir / "jobs",
        persist_names={GENERATE_BATCH_JOB, COMPARE_BATCH_JOB},
        recover=_recover_job,
    )
    app.state.config = config
    app.state.generation_reuse = GenerationReuse(config.runtime.output_dir)
    app.state.config_path = resolved_config_path
    app.state.node_workspace = node_workspace or NodeWorkspace(design_root=config.legacy.design_root)
    app.state.node_pool_service = NodePoolService(
        workspace=app.state.node_workspace,
        project_requires=config.web.project_requires,
        base_dir=Path.cwd(),
    )
    app.state.node_save_previews = NodeSavePreviewStore()
    roots: list[str | Path] = [
        config.runtime.output_dir,
        "outputs",
        Path(config.runtime.output_dir) / "compares",
        Path("outputs") / "compares",
        "output",
        Path("output") / ".template_cache",
        Path("outputs") / ".template_cache",
        "examples/batches/outputs",
    ]
    if hasattr(config, "legacy"):
        if getattr(config.legacy, "design_root", None):
            roots.append(config.legacy.design_root)
        if getattr(config.legacy, "tags_machine_root", None):
            roots.append(config.legacy.tags_machine_root)
    roots.extend(config.web.history_roots)
    app.state.compare_v2_store = CompareV2Store(
        root=compare_v2_dir or COMPARE_V2_ROOT,
        legacy_path=compare.AUTOSAVE_PATH,
        design_root=design_root,
        legacy_design_root=config.web.compare_legacy_design_root,
    )
    app.state.result_index = result_index or ResultIndex(
        roots=roots, thumb_dir=web_data_dir / "thumbs",
        image_registry=app.state.compare_v2_store.root / "registered_images.sqlite3",
    )
    app.state.compare_v2_store.position_image_resolver = getattr(app.state.result_index, "resolve_image", None)
    app.state.history_compare_import = HistoryCompareImport(app.state.compare_v2_store, config.runtime.output_dir)
    for ext_root in app.state.compare_v2_store.list_external_roots():
        app.state.result_index.add_root(ext_root)
    app.state.output_history = OutputHistory(
        config.runtime.output_dir,
        extra_roots=config.web.history_roots,
        index_path=web_data_dir / "history_index.sqlite3",
    )
    app.state.comfyui_targets = ComfyUITargetService(config.comfyui)
    app.state.novelai_tokens = novelai_token_store or NovelAITokenStore(
        web_data_dir / "novelai_tokens.json",
        config_token=lambda: novelai.resolve_config_token(config),
        config_base_url=lambda: config.novelai.base_url,
    )
    # 上次关掉时还没登录完的账号，服务启动后继续在后台登录。放在启动钩子里：
    # 测试直接 TestClient(app) 不触发启动钩子，不会拿真实账号去登录。
    app.router.on_startup.append(app.state.novelai_tokens.kick_login_queue)
    # 启动后在后台自动预热出图历史 SQLite 节点索引，进入出图历史页时直接秒开。
    app.router.on_startup.append(app.state.output_history.start_background_warmup)
    # 启动后在后台自动为缺少相似度的 Compare v2 历史实验补算相似度。
    app.router.on_startup.append(app.state.compare_v2_store.start_background_similarity_backfill)
    policy_provider = build_prompt_policy_provider(
        config,
        config_path=resolved_config_path,
    )
    app.state.generation_api = GenerationJsonApi(
        service=GenerationService(
            policy_provider=policy_provider,
            design_root=config.legacy.design_root,
            policy_relative_to=resolved_config_path.resolve().parent,
        ),
        artist_loader=app.state.node_workspace.read_artist_node,
        generation_executor=generation_executor
        or _default_generation_executor(
            config,
            app.state.comfyui_targets,
            app.state.novelai_tokens,
        ),
    )
    app.state.contract_service = ContractService(
        root=contract_root(config),
        design_root=config.legacy.design_root,
        output_dir=config.runtime.output_dir,
        formats_dir=config.contract.formats_dir,
        config_path=resolved_config_path,
    )
    store = app.state.contract_service.store
    store.history = ContractHistory(store, web_data_dir / "contract_history.sqlite3")
    app.router.on_startup.append(store.history.start)
    app.router.on_shutdown.append(store.history.stop)
    app.state.llm_client = llm_client or LLMClient(config.llm)
    app.state.style_lab_store = WorkspaceStore(style_lab_dir)
    app.state.style_lab_service = StyleLabService(
        store=app.state.style_lab_store,
        job_manager=app.state.job_manager,
        generation_api=app.state.generation_api,
        llm_client=app.state.llm_client,
        artist_root=app.state.node_workspace.artist_repository.artist_root,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[],
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1):\d+$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_exception_handler(ApiError, api_error_handler)
    app.include_router(health.router, prefix="/api", tags=["health"])
    app.include_router(jobs.router, prefix="/api", tags=["jobs"])
    app.include_router(nodes.router, prefix="/api", tags=["nodes"])
    app.include_router(node_pools.router, prefix="/api", tags=["node-pools"])
    app.include_router(compose.router, prefix="/api", tags=["compose"])
    app.include_router(generate.router, prefix="/api", tags=["generate"])
    app.include_router(results.router, prefix="/api", tags=["results"])
    app.include_router(image_meta.router, prefix="/api", tags=["image-meta"])
    app.include_router(compare.router, prefix="/api", tags=["compare"])
    app.include_router(contracts.router, prefix="/api", tags=["contracts"])
    app.include_router(comfyui.router, prefix="/api", tags=["comfyui"])
    app.include_router(novelai.router, prefix="/api", tags=["novelai"])
    app.include_router(style_lab.router, prefix="/api", tags=["style-lab"])
    app.include_router(style_lab_workflow.router, prefix="/api", tags=["style-lab"])

    resolved_static_dir = _resolve_static_dir(static_dir)
    if resolved_static_dir is not None:
        # 服务器部署：前端构建产物与 API 同源托管，必须在所有 API 路由之后挂载。
        app.mount("/", StaticFiles(directory=resolved_static_dir, html=True), name="frontend")
    else:
        @app.get("/", include_in_schema=False)
        def root():
            return {
                "message": "PromptAtelier Backend API is running.",
                "frontend_ui": "http://127.0.0.1:53173",
                "api_docs": "/docs",
            }

    return app


def _resolve_static_dir(static_dir: str | Path | None) -> Path | None:
    """解析前端构建目录：显式参数 > 环境变量；都没有时不托管前端。"""
    value = static_dir or os.environ.get(STATIC_DIR_ENV_VAR)
    if not value:
        return None
    path = Path(value)
    if not (path / "index.html").is_file():
        raise RuntimeError(
            f"Frontend build not found at {path}; run `npm run build` in web/ first"
        )
    return path


def _default_generation_executor(
    config,
    comfyui_targets: ComfyUITargetService | None = None,
    novelai_tokens: NovelAITokenStore | None = None,
) -> GenerationExecutor:
    def executor(
        request: RenderRequest,
        options: Mapping[str, Any],
    ) -> GenerationResult:
        is_comfyui = request.backend == "comfyui"
        target = (options.get("comfyui_target") or None) if is_comfyui else None
        tracking = comfyui_targets.track(target) if is_comfyui and comfyui_targets else nullcontext()
        retry = options.get("retry_policy")
        with tracking:
            return execute_render_request(
                _with_active_novelai_token(config, novelai_tokens) if not is_comfyui else config,
                request,
                output_dir=options.get("output_dir"),
                image_format=str(options.get("image_format") or config.defaults.image_format),
                comfyui_target=target,
                on_progress=options.get("on_progress"),
                retry_policy=FixedRetryPolicy.model_validate(retry) if retry is not None else None,
                cancel_event=options.get("cancel_event") if retry is not None else None,
            )

    return executor


def _with_active_novelai_token(config, novelai_tokens: NovelAITokenStore | None):
    """每次网页出图（含画风实验室）时读取网页里选中的 token 与线路地址，切换后下一张图立即生效。"""
    if novelai_tokens is None:
        return config
    token, base_url = novelai_tokens.active_credentials()
    updates: dict[str, Any] = {}
    if token and token != config.novelai.access_token:
        updates["access_token"] = token
    if base_url and base_url.rstrip("/") != (config.novelai.base_url or "").rstrip("/"):
        updates["base_url"] = base_url
    if not updates:
        return config
    return config.model_copy(
        update={"novelai": config.novelai.model_copy(update=updates)}
    )
