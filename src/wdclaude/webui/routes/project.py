"""项目路由：目录树、文件只读预览、项目根设置（规格 6.1）。"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request

from ..service.project_service import FileNotFoundError_, PathNotAllowedError
from . import deps
from .common import error, ok, require_auth, run_sync

__all__ = ["router"]

router = APIRouter(prefix="/api/project", tags=["project"])


@router.get("/tree")
async def project_tree(request: Request, path: str = "", depth: int = 4) -> Any:
    """目录树（只读）。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        tree = await run_sync(deps.projects.tree, path or None, int(depth or 4))
    except PathNotAllowedError as exc:
        return error("FORBIDDEN", str(exc), status=403)
    except FileNotFoundError_ as exc:
        return error("NOT_FOUND", str(exc), status=404)
    return ok({"tree": tree})


@router.get("/file")
async def project_file(request: Request, path: str = "") -> Any:
    """文件只读预览。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        data = await run_sync(deps.projects.read_file, path)
    except PathNotAllowedError as exc:
        return error("FORBIDDEN", str(exc), status=403)
    except FileNotFoundError_ as exc:
        return error("NOT_FOUND", str(exc), status=404)
    return ok(data)


@router.get("/root")
async def get_project_root(request: Request) -> Any:
    """查询当前项目根。"""

    deny = require_auth(request)
    if deny:
        return deny
    return ok({"project_root": str(deps.projects.project_root).replace("\\", "/")})


@router.post("/root")
async def set_project_root(request: Request) -> Any:
    """设置当前项目根（需目录存在）。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    path = str(body.get("project_root") or body.get("path") or "")
    try:
        result = await run_sync(deps.projects.set_project_root, path)
    except FileNotFoundError_ as exc:
        return error("NOT_FOUND", str(exc), status=404)
    except PathNotAllowedError as exc:
        return error("FORBIDDEN", str(exc), status=403)
    # 同步到引擎侧沙箱管理器（等价 CLI 执行 /init --proj_root）：后续代码读写以该目录为项目根
    try:
        from ...utility.llm_api_msg import project_root_mgr

        await run_sync(project_root_mgr.set_project_root, path)
    except Exception:  # noqa: BLE001
        pass
    return ok(result)
