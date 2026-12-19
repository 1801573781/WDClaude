"""认证路由：登录、登出、登录态查询。"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import deps
from .common import current_token, error, ok

__all__ = ["router"]

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login")
async def login(request: Request) -> Any:
    """口令登录，成功后返回 Token（并可选择写入 Cookie）。"""

    auth = deps.auth
    if auth is None:
        return ok({"authenticated": True, "auth_enabled": False})

    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    password = str((body or {}).get("password") or "")
    record = auth.login(password)
    if record is None:
        return error("INVALID_PASSWORD", "口令不正确", status=401)

    response = JSONResponse(
        content={
            "ok": True,
            "data": {"token": record["token"], "expires_at": record["expires_at"]},
        }
    )
    response.set_cookie(
        "wdclaude_token",
        record["token"],
        httponly=True,
        samesite="lax",
        max_age=int(auth._token_ttl),
    )
    return response


@router.post("/logout")
async def logout(request: Request) -> Any:
    """注销当前 Token。"""

    auth = deps.auth
    token = current_token(request)
    if auth is not None and token:
        auth.logout(token)
    response = JSONResponse(content={"ok": True, "data": {"logged_out": True}})
    response.delete_cookie("wdclaude_token")
    return response


@router.get("/me")
async def me(request: Request) -> Any:
    """查询当前登录态（前端首屏判断是否需要登录页）。"""

    auth = deps.auth
    if auth is None:
        return ok({"authenticated": True, "auth_enabled": False})
    token = current_token(request)
    valid = bool(token and auth.is_valid(token))
    if not valid:
        return error("UNAUTHORIZED", "未登录或登录已过期", status=401)
    return ok({"authenticated": True, "auth_enabled": True})
