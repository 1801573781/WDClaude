"""路由通用依赖：鉴权校验、统一错误响应、同步转异步包装。"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, Optional

from fastapi import Request
from fastapi.responses import JSONResponse

from . import deps

__all__ = ["error", "require_auth", "current_token", "run_sync", "ok"]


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


async def run_sync(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """把阻塞的同步调用丢到线程池执行，避免阻塞事件循环。"""

    return await asyncio.to_thread(func, *args, **kwargs)
