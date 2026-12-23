"""路由通用依赖：鉴权校验、统一错误响应、同步转异步包装。"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, Optional

from fastapi import Request
from fastapi.responses import JSONResponse

from ...utility.dir_settings import DEFAULT_USERNAME, settings_store
from . import deps

__all__ = [
    "error",
    "require_auth",
    "current_token",
    "current_username",
    "require_settings",
    "run_sync",
    "ok",
]


def ok(data: Any = None, **extra: Any) -> Dict[str, Any]:
    """成功响应体。"""

    body: Dict[str, Any] = {"ok": True, "data": data}
    body.update(extra)
    return body


def error(code: str, message: str, status: int = 400, detail: str = "") -> JSONResponse:
    """统一错误响应 ``{code, message, detail}``。"""

    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "detail": detail},
    )


def current_token(request: Request) -> Optional[str]:
    """从请求中提取 Token（支持 Bearer / Cookie）。"""

    headers: Dict[str, str] = dict(request.headers)
    cookies = dict(request.cookies or {})
    auth = deps.auth
    if auth is None:
        return None
    return auth.extract_token(headers, cookies)


def require_auth(request: Request) -> Optional[JSONResponse]:
    """校验登录态；未登录返回 401 响应对象（由调用方直接 return）。"""

    auth = deps.auth
    if auth is None:
        return None
    token = current_token(request)
    if token and auth.is_valid(token):
        return None
    return error("UNAUTHORIZED", "未登录或登录已过期", status=401)


def current_username(request: Request) -> str:
    """当前请求对应的用户名（未登录/无认证时返回默认 adm）。"""

    auth = deps.auth
    if auth is None:
        return DEFAULT_USERNAME
    return auth.username_of(current_token(request))


def require_settings(request: Request) -> Optional[JSONResponse]:
    """校验登录 + 目录配置就绪（未设置 code_project/workspace 则不允许做任何事）。"""

    deny = require_auth(request)
    if deny:
        return deny
    username = current_username(request)
    if not settings_store.is_ready(username):
        return error(
            "SETTINGS_REQUIRED",
            "请先在「配置」中设置编码项目目录（code_project）与工作区（workspace）",
            status=403,
        )
    return None


async def run_sync(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """把阻塞的同步调用丢到线程池执行，避免阻塞事件循环。"""

    return await asyncio.to_thread(func, *args, **kwargs)
