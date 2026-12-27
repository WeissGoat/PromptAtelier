from __future__ import annotations

import argparse
from functools import partial
import json
import os
from pathlib import Path
import sys
from threading import Thread

from fastapi import FastAPI

if sys.platform == "win32":
    import asyncio
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn


def _refresh_category_view(
    args: argparse.Namespace, config_path: str | Path | None
) -> bool:
    """返回分类视图是否可能有变动，供 Web 判断是否需要清除缓存。"""
    from tags_machine_core.web.category_view import refresh_category_view_at_startup

    try:
        report = refresh_category_view_at_startup(
            config_path=config_path,
            explicit_root=args.category_view_root,
            mode=args.refresh_category_view,
            pull=not args.skip_category_view_pull,
        )
    except Exception as exc:  # noqa: BLE001 - 刷新失败不应该让 Web 起不来
        if args.category_view_strict:
            raise SystemExit(f"[category-view] refresh failed (strict): {exc}") from exc
        print(f"[category-view] refresh failed: {type(exc).__name__}: {exc}", flush=True)
        return True
    print("[category-view] " + json.dumps(report, ensure_ascii=False), flush=True)
    if not report.get("ok"):
        detail = report.get("error") or report.get("skipped") or "see report above"
        if args.category_view_strict:
            raise SystemExit(f"[category-view] refresh failed (strict): {detail}")
        print(
            f"[category-view] view may be stale: {detail}",
            flush=True,
        )
    stats = report.get("stats") or {}
    return bool(
        not report.get("ok") or stats.get("linked") or stats.get("stale_removed")
        or report.get("pull_design_repo", {}).get("pulled")
        or report.get("pull_action_repo", {}).get("pulled")
    )


def _refresh_clothing_pool(
    args: argparse.Namespace, config_path: str | Path | None
) -> bool:
    """增量生成服装节点库，返回是否可能有变动。"""
    from tags_machine_core.web.clothing_pool import refresh_clothing_pool_at_startup

    try:
        report = refresh_clothing_pool_at_startup(
            config_path=config_path,
            explicit_root=args.category_view_root,
            export_root=args.clothing_pool_dir,
            force=args.refresh_clothing_pool,
        )
    except Exception as exc:  # noqa: BLE001 - 派生库生成失败不应该让 Web 起不来
        print(f"[clothing-pool] refresh failed: {type(exc).__name__}: {exc}", flush=True)
        return True
    print("[clothing-pool] " + json.dumps(report, ensure_ascii=False), flush=True)
    if not report.get("ok"):
        detail = report.get("error") or report.get("skipped") or "see report above"
        print(
            f"[clothing-pool] pool may be stale: {detail}",
            flush=True,
        )
    return bool(not report.get("ok") or report.get("stats", {}).get("exported"))


def _can_refresh_in_background(args: argparse.Namespace, config_path: str | Path | None) -> bool:
    if (
        not args.background_refresh or args.reload or args.refresh_category_view != "relink"
        or args.category_view_strict or args.refresh_clothing_pool
    ):
        return False

    from .category_view import load_design_root, resolve_category_view_root
    from .clothing_pool import CLOTHING_DIR_NAME

    try:
        design_root = load_design_root(config_path) if config_path else None
        root = resolve_category_view_root(design_root, args.category_view_root)
        # A fresh checkout has manifests but no usable links. Do not serve empty pools.
        if root is None or not any(p.is_file() for p in root.glob("pn_*/*/tags.txt")):
            return False
        if args.skip_clothing_pool:
            return True
        pool = (
            Path(args.clothing_pool_dir).expanduser()
            if args.clothing_pool_dir else root.parent / CLOTHING_DIR_NAME
        )
        return any(p.is_file() for p in pool.rglob("meta.yaml"))
    except OSError:
        return False


def _refresh_materials(
    args: argparse.Namespace, config_path: str | Path | None, app: FastAPI | None = None
) -> None:
    def invalidate(role: str) -> None:
        if app is not None:
            app.state.node_pool_service.invalidate(role)
            index = getattr(app.state, "node_library_index", None)
            if index is not None:
                index.invalidate(role)

    # Clothing discovery must see the finished action views, even in background mode.
    if _refresh_category_view(args, config_path):
        invalidate("action")
    if args.skip_clothing_pool:
        print('[clothing-pool] {"ok": true, "skipped": "--skip-clothing-pool"}', flush=True)
    elif _refresh_clothing_pool(args, config_path):
        invalidate("clothing")


def _app_with_refresh(args: argparse.Namespace, config_path: str | Path | None) -> FastAPI:
    from .app import create_app

    app = create_app(config_path=config_path)

    def start_refresh() -> None:
        print("[startup] 使用现有素材，正在后台刷新素材库", flush=True)
        Thread(
            target=_refresh_materials, args=(args, config_path, app),
            name="web-material-refresh", daemon=True,
        ).start()

    app.router.on_startup.append(start_refresh)
    return app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PromptAtelier Web API server")
    parser.add_argument("--config", help="配置文件路径；默认优先读取 configs/local.yaml")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址")
    parser.add_argument("--port", type=int, default=53211, help="监听端口")
    parser.add_argument(
        "--static-dir",
        help="同源托管的前端构建目录（如 web/dist）；服务器部署时使用",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="启用 uvicorn reload，适合开发后端时使用",
    )
    parser.add_argument(
        "--refresh-category-view",
        nargs="?",
        const="relink",
        choices=["relink", "rebuild"],
        default=None,
        help=(
            "启动前刷新动作分类视图 pn_*/stn_*：默认 relink（git pull 后按 manifest 增量复刻链接，"
            "不改 manifest）；传 rebuild 则重新解析 classify.yaml 并重写 manifest"
        ),
    )
    parser.add_argument(
        "--background-refresh",
        action="store_true",
        help="本机已有可用视图和服装库时在后台补链、更新服装，首次初始化仍同步执行",
    )
    parser.add_argument(
        "--category-view-root",
        help="动作改2 仓库根目录；默认由配置文件 legacy.design_root 推断",
    )
    parser.add_argument(
        "--skip-category-view-pull",
        action="store_true",
        help="刷新分类视图前不执行 git pull（离线 / 不想联网时使用）",
    )
    parser.add_argument(
        "--category-view-strict",
        action="store_true",
        help="分类视图刷新失败时直接退出，而不是带病启动（CI / 部署校验用）",
    )
    parser.add_argument(
        "--skip-clothing-pool",
        action="store_true",
        help="启动时不本地生成服装节点库（design/服装）",
    )
    parser.add_argument(
        "--refresh-clothing-pool",
        action="store_true",
        help="忽略上次检查记录，强制重跑服装节点库生成",
    )
    parser.add_argument(
        "--clothing-pool-dir",
        help="服装节点库目录；默认 design/服装（动作改2 的兄弟目录）",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.config:
        os.environ["TAGS_MACHINE_CONFIG"] = args.config
    if args.static_dir:
        os.environ["PROMPTATELIER_STATIC_DIR"] = args.static_dir
    src_dir = str(Path(__file__).resolve().parents[2])
    factory = "tags_machine_core.web:create_app"
    if args.refresh_category_view:
        from tags_machine_core.web.app import resolve_web_config_path

        try:
            config_path = resolve_web_config_path(args.config)
        except Exception as exc:  # noqa: BLE001 - 定位不到配置就各自降级
            print(f"[startup] config not resolved: {type(exc).__name__}: {exc}", flush=True)
            config_path = None
        if _can_refresh_in_background(args, config_path):
            factory = partial(_app_with_refresh, args, config_path)
        else:
            _refresh_materials(args, config_path)
    loop_opt = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"
    uvicorn.run(
        factory,
        factory=True,
        host=args.host,
        port=args.port,
        reload=args.reload,
        reload_dirs=[src_dir] if args.reload else None,
        loop=loop_opt,
    )


if __name__ == "__main__":
    main()
