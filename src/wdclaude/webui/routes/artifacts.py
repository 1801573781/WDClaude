"""产物路由：读取预览与下载（规格 6.1）。

全部路径经 ProjectService 沙箱校验，越界返回 403。
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from ..service.project_service import FileNotFoundError_, PathNotAllowedError
from . import deps
from .common import error, ok, require_auth, run_sync

__all__ = ["router"]

router = APIRouter(prefix="/api/artifacts", tags=["artifacts"])


@router.get("")
async def read_artifact(request: Request, path: str = "") -> Any:
    """读取产物（文本/表格/图片元信息）。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        data = await run_sync(deps.artifacts.preview, path)
    except PathNotAllowedError as exc:
        return error("FORBIDDEN", str(exc), status=403)
    except FileNotFoundError_ as exc:
        return error("NOT_FOUND", str(exc), status=404)
    return ok(data)


@router.get("/download")
async def download_artifact(request: Request, path: str = "") -> Any:
    """下载产物文件。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        info = await run_sync(deps.artifacts.download_info, path)
    except PathNotAllowedError as exc:
        return error("FORBIDDEN", str(exc), status=403)
    except FileNotFoundError_ as exc:
        return error("NOT_FOUND", str(exc), status=404)
    return FileResponse(path=info["path"], filename=info["name"], media_type=info["media_type"])


@router.get("/reports")
async def list_reports(request: Request, limit: int = 100) -> Any:
    """列出报告类产物。"""

    deny = require_auth(request)
    if deny:
        return deny
    items = await run_sync(deps.artifacts.list_reports, int(limit or 100))
    return ok({"items": items, "total": len(items)})
