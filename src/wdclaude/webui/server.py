"""FastAPI 应用装配（规格第 10 节 / 6.1）。

职责：
- 创建 FastAPI app
- 装配服务层依赖（SessionManager / CommandService / ArtifactService / ProjectService / Auth）
- 注册 REST 路由与 WebSocket 端点
- 挂载前端静态资源（若已构建）
- 提供 ``run_web_server(host, port)`` 启动入口
"""

from __future__ import annotations

import socket
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .adapters import ask_user_bridge
from .auth import get_auth
from .routes import init_deps
from .routes import artifacts as artifacts_route
from .routes import auth as auth_route
from .routes import bugs as bugs_route
from .routes import conversations as conversations_route
from .routes import memory as memory_route
from .routes import project as project_route
from .routes import settings as settings_route
from .routes import skills as skills_route
from .routes import tests as tests_route
from .routes import uploads as uploads_route
from .routes import utils as utils_route
from .routes import video_analysis as video_analysis_route
from .service.artifact_service import ArtifactService
from .service.command_service import CommandService
from .service.project_service import ProjectService
from .service.session_manager import SessionManager
from .storage import repo_root
from .ws import events as ws_events

__all__ = ["create_app", "run_web_server"]


class PortInUseError(OSError):
    """目标端口已被占用（启动前预检或绑定阶段发现）。"""


def _describe_port_owner(port: int) -> str:
    """尝试找出占用端口的进程，返回可读描述（失败返回空串）。"""

    try:  # psutil 是可选依赖
        import psutil  # type: ignore

        for conn in psutil.net_connections(kind="tcp"):
            if conn.laddr and conn.laddr.port == port and conn.status == "LISTEN":
                pid = conn.pid
                if not pid:
                    continue
                try:
                    proc = psutil.Process(pid)
                    return f"[PID {pid}] {proc.name()}"
                except Exception:  # noqa: BLE001
                    return f"[PID {pid}]"
    except Exception:  # noqa: BLE001
        pass
    return ""


def _ensure_port_available(host: str, port: int) -> None:
    """绑定前预检：端口被占用时立即抛出 PortInUseError（带修复建议）。

    Windows 上 SO_REUSEADDR 语义与 Linux 不同，可被已监听套接字共享，
    因此这里不设置 SO_REUSEADDR，直接尝试独占绑定以判断真实占用。
    """

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((host, port))
    except OSError as exc:
        owner = _describe_port_owner(port)
        owner_txt = f"（占用进程：{owner}）" if owner else ""
        raise PortInUseError(
            f"端口 {port} 已被占用，无法在 {host}:{port} 启动 Web UI{owner_txt}。\n"
            f"  处理方式：\n"
            f"  1) 关闭已运行的 WDClaude Web 服务（或占用该端口的程序）后重试；\n"
            f"  2) 或换一个端口启动：start_web.bat --port {port + 1}"
        ) from exc
    finally:
        probe.close()


def _frontend_dist() -> Optional[Path]:
    """返回前端构建产物目录（若存在）。"""

    candidate = repo_root() / "frontend" / "dist"
    if candidate.exists() and candidate.is_dir():
        return candidate
    return None


def create_app(
    host: str = "127.0.0.1",
    port: int = 8765,
    password: Optional[str] = None,
) -> FastAPI:
    """创建并装配 FastAPI 应用。"""

    app = FastAPI(title="WDClaude Web UI", version=__version__)

    # ===== 服务层装配 =====
    # 默认项目根 = 启动目录（与 CLI「启动即项目」一致），并同步到引擎侧
    # project_root_mgr。否则任何代码写入都会被判「越界」并弹出阻塞式确认，
    # Web 端没人回答时只能干等 10 分钟超时后被当作拒绝。
    projects = ProjectService()
    try:
        from ..paths import paths as _paths
        from ..utility.llm_api_msg import project_root_mgr

        default_root = str(_paths.b_root)
        projects.set_project_root(default_root)
        project_root_mgr.set_project_root(default_root)
    except Exception:  # noqa: BLE001 - 默认根设置失败不阻断服务启动
        pass
    artifacts = ArtifactService(projects)
    commands = CommandService(projects, artifacts)
    sessions = SessionManager()
    auth = get_auth(password=password)

    try:
        from ..skill_center import create_default_service
        from ..skill_center import factory as skill_factory

        skills = create_default_service()
        skill_factory.set_service(skills)
    except Exception:  # noqa: BLE001 - 技能服务初始化失败不阻断服务启动
        skills = None

    init_deps(sessions, commands, projects, artifacts, auth, skills)

    # 应用已保存的目录配置（users.json）：否则重启后运行时根目录仍是启动目录，
    # 「编码项目目录 / 工作区」要等到用户在设置里再点一次保存才生效。
    # 必须放在 init_deps 之后：_apply_dirs 会同步到 deps.projects。
    try:
        from ..utility.dir_settings import DEFAULT_USERNAME, settings_store

        saved = settings_store.get(DEFAULT_USERNAME)
        if saved.get("code_project") or saved.get("workspace"):
            from .routes.settings import _apply_dirs

            _apply_dirs(saved.get("code_project", ""), saved.get("workspace", ""))
    except Exception:  # noqa: BLE001
        pass
    from .routes import deps as deps_container

    deps_container.started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    deps_container.version = __version__

    # ===== AskUserQuestion 回答桥 =====
    ask_user_bridge.get_default_bridge().install()

    # ===== Computer Use 授权确认回调（Web 端）=====
    # CLI 在 mycli 启动时把 approval 的询问回调接到终端输入；Web 服务进程
    # 不跑 mycli，若不注册回调，ApprovalManager._ask_user 会保守返回空串，
    # 用户看不到任何授权弹窗就被判定「用户拒绝授权该应用的操作」。
    # 此处改接问答桥：授权请求作为 ask_user 事件推给前端，用户回答后回传。
    try:
        from ..llm_tool.registry import bootstrap_providers, tool_registry

        bootstrap_providers()
        _cu_provider = tool_registry.get_provider_of("cua_observe")
        if _cu_provider is not None:
            _cu_provider._ensure_init()
            _cu_mgr = getattr(_cu_provider, "_approval", None)
            if _cu_mgr is not None:
                from .adapters.ask_user_bridge import provide_with_active

                def _cu_ask(prompt: str, choices=None) -> str:
                    return provide_with_active(prompt, list(choices) if choices else None) or ""

                _cu_mgr.set_ask_callback(_cu_ask)
    except Exception:  # noqa: BLE001 - CU 关闭或初始化失败不影响服务启动
        pass

    # ===== 中间件 =====
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if host in {"127.0.0.1", "localhost"} else [],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ===== 目录配置就绪拦截（需求 6：未设置 code_project/workspace 不能做任何事）=====
    _SETTINGS_WHITELIST = ("/api/auth", "/api/settings", "/api/health")

    @app.middleware("http")
    async def _settings_guard(request, call_next):  # noqa: ANN001
        path = request.url.path or ""
        if path.startswith("/api") and not path.startswith(_SETTINGS_WHITELIST):
            auth_mgr = deps_container.auth
            if auth_mgr is not None:
                headers = dict(request.headers)
                cookies = dict(request.cookies or {})
                token = auth_mgr.extract_token(headers, cookies)
                if token and auth_mgr.is_valid(token):
                    username = auth_mgr.username_of(token)
                    from ..utility.dir_settings import settings_store

                    if not settings_store.is_ready(username):
                        return JSONResponse(
                            status_code=403,
                            content={
                                "code": "SETTINGS_REQUIRED",
                                "message": "请先在「配置」中设置编码项目目录（code_project）与工作区（workspace）",
                                "detail": "",
                            },
                        )
        return await call_next(request)

    # ===== 路由注册 =====
    app.include_router(auth_route.router)
    app.include_router(conversations_route.router)
    app.include_router(project_route.router)
    app.include_router(settings_route.router)
    app.include_router(skills_route.router)
    app.include_router(artifacts_route.router)
    app.include_router(memory_route.router)
    app.include_router(bugs_route.router)
    app.include_router(tests_route.router)
    app.include_router(uploads_route.router)
    app.include_router(utils_route.router)
    app.include_router(video_analysis_route.router)
    app.include_router(ws_events.router)

    # ===== 全局异常处理 =====
    @app.exception_handler(Exception)
    async def _unhandled(request, exc):  # noqa: ANN001
        return JSONResponse(
            status_code=500,
            content={"code": "INTERNAL_ERROR", "message": str(exc), "detail": ""},
        )

    # ===== 前端静态资源 =====
    dist = _frontend_dist()
    if dist is not None:
        assets = dist / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(str(dist / "index.html"))

        dist_root = dist.resolve()

        @app.get("/{full_path:path}")
        async def spa_fallback(full_path: str) -> FileResponse:
            """优先返回 dist 内静态文件，其余回退到 index.html（API 路径除外）。"""

            if full_path.startswith("api/") or full_path.startswith("ws/"):
                return JSONResponse(
                    status_code=404,
                    content={"code": "NOT_FOUND", "message": "接口不存在", "detail": full_path},
                )
            candidate = (dist_root / full_path).resolve()
            if candidate.is_file() and dist_root in candidate.parents:
                return FileResponse(str(candidate))
            return FileResponse(str(dist_root / "index.html"))

    return app


def run_web_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    password: Optional[str] = None,
) -> None:
    """启动 Web 服务（uvicorn）。"""

    import uvicorn

    # 端口占用预检：放在最前面，避免先跑一遍 /init 再在 uvicorn 绑定阶段
    # 抛出难以理解的 "[Errno 10048] ..." 报错。
    try:
        _ensure_port_available(host, port)
    except PortInUseError as exc:
        print("=" * 60)
        print(f"[启动失败] {exc}")
        print("=" * 60)
        raise SystemExit(1)

    app = create_app(host=host, port=port, password=password)

    # 启动自动执行 /init：生成/增量刷新项目工程树，后续会话 LLM 初始化时自动注入
    try:
        from ..utility.project_init import auto_init_project, resolve_project_root

        _auto_root = resolve_project_root()
        print(f"[WDClaude] 正在准备项目工程树（自动 /init）: {_auto_root}")
        # 与 CLI 启动一致：完整展示 /init 的扫描提示、逐文件清单与执行总结，
        # 不再静默（静默时用户只看到长时间无输出，体验差）
        auto_init_project(_auto_root, silent=False)
    except Exception as exc:  # noqa: BLE001
        print(f"[WDClaude] 自动 /init 失败（不阻断启动）：{exc}")

    backend = websocket_backend()
    if not backend:
        print("=" * 60)
        print("[警告] 未检测到 WebSocket 后端库（websockets / wsproto）。")
        print("      uvicorn 会拒绝 WebSocket 升级请求，实时推送不可用。")
        print("      （前端会自动降级为 HTTP 轮询，仍可使用，但建议安装）")
        print("      修复：pip install websockets")
        print("=" * 60)
    else:
        print(f"WDClaude Web UI 已启动： http://{host}:{port}  (ws backend: {backend})")

    auth = get_auth(password=password)
    generated = auth.consume_generated_password()
    if generated:
        print("=" * 60)
        print("WDClaude Web UI 首次启动，已生成访问口令：")
        print(f"  口令: {generated}")
        print(f"  地址: http://{host}:{port}")
        print("  口令哈希已保存至 .wdclaude/config/webui.yaml")
        print("=" * 60)
    elif password:
        print("=" * 60)
        print("Web UI 访问口令已按 --web-password 设置，并写入 .wdclaude/config/webui.yaml")
        print(f"  地址: http://{host}:{port}")
        print("=" * 60)
    else:
        print(f"Web UI 地址: http://{host}:{port}")
        print("  访问口令使用 .wdclaude/config/webui.yaml 中保存的哈希。")
        print("  忘记口令？加参数 --web-password 新口令 重启即可重置，或删除该文件后重启（会生成新口令并打印）。")

    uvicorn.run(app, host=host, port=port, log_level="info")


def websocket_backend() -> str:
    """返回可用的 WebSocket 后端库名（uvicorn 需要其一），缺失返回空串。"""

    import importlib

    for name in ("websockets", "wsproto"):
        try:
            importlib.import_module(name)
            return name
        except Exception:  # noqa: BLE001
            continue
    return ""
