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
    """口令登录，成功后返回 Token（并可选择写入 Cookie）。

    新增可选 username 字段，默认 adm（与既有口令配套的默认账号）。
    """

    auth = deps.auth
    if auth is None:
        return ok({"authenticated": True, "auth_enabled": False})

    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    password = str((body or {}).get("password") or "")
    username = str((body or {}).get("username") or "adm").strip() or "adm"
    record = auth.login(password, username)
    if record is None:
        return error("INVALID_PASSWORD", "口令不正确", status=401)

    # 该用户已保存的目录配置立即生效（登录即切到自己的 code_project / workspace）
    try:
        from ...utility.dir_settings import settings_store
        from .settings import _apply_dirs

        conf = settings_store.get(username)
        _apply_dirs(conf.get("code_project", ""), conf.get("workspace", ""), username)
    except Exception:  # noqa: BLE001 - 同步失败不阻断登录
        pass

    response = JSONResponse(
        content={
            "ok": True,
            "data": {
                "token": record["token"],
                "username": record.get("username", username),
                "expires_at": record["expires_at"],
            },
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
    """查询当前登录态（前端首屏判断是否需要登录页），并带出用户名与目录配置。"""

    auth = deps.auth
    if auth is None:
        return ok({"authenticated": True, "auth_enabled": False, "username": "adm"})
    token = current_token(request)
    valid = bool(token and auth.is_valid(token))
    if not valid:
        return error("UNAUTHORIZED", "未登录或登录已过期", status=401)
    username = auth.username_of(token)
    from ...utility.dir_settings import settings_store

    conf = settings_store.get(username)
    return ok(
        {
            "authenticated": True,
            "auth_enabled": True,
            "username": username,
            "code_project": conf["code_project"],
            "workspace": conf["workspace"],
            "settings_ready": bool(conf["code_project"] and conf["workspace"]),
        }
    )
