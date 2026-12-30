"""视频分析路由：列出视频任务的中间文件（spec/video_analysis_spec.md 第 6 节）。

- GET /api/video/analysis/sessions  列出所有会话及其视频任务摘要
- GET /api/video/analysis/files     某任务的文件树（复用 ProjectService.tree）
文件预览/下载/打开/定位复用 /api/artifacts 接口。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ...video import analysis_store
from . import deps
from .common import error, ok, require_auth, run_sync

__all__ = ["router"]

router = APIRouter(prefix="/api/video/analysis", tags=["video_analysis"])


@router.get("/sessions")
async def video_analysis_sessions(request: Request) -> Any:
    """列出所有会话及其视频任务摘要。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        root = await run_sync(analysis_store.analysis_root)
        sessions = await run_sync(analysis_store.list_sessions)
    except Exception as exc:  # noqa: BLE001
        return error("VIDEO_ANALYSIS_ERROR", str(exc), status=500)
    return ok({"root": str(root).replace("\\", "/"), "sessions": sessions})


@router.get("/files")
async def video_analysis_files(request: Request, conversation_id: str = "", task: str = "") -> Any:
    """某任务的文件树（复用 ProjectService.tree）。"""

    deny = require_auth(request)
    if deny:
        return deny
    target = await run_sync(analysis_store.task_dir_of, conversation_id, task)
    if target is None:
        return error("NOT_FOUND", "视频任务不存在", status=404)
    try:
        tree = await run_sync(deps.projects.tree, str(target), 4)
    except Exception as exc:  # noqa: BLE001
        return error("VIDEO_ANALYSIS_ERROR", str(exc), status=500)
    return ok({"tree": tree})


@router.delete("/task")
async def video_analysis_delete_task(
    request: Request, conversation_id: str = "", task: str = ""
) -> Any:
    """删除某视频任务的中间文件目录。"""

    deny = require_auth(request)
    if deny:
        return deny
    target = await run_sync(analysis_store.task_dir_of, conversation_id, task)
    if target is None:
        return error("NOT_FOUND", "视频任务不存在", status=404)
    deleted = await run_sync(analysis_store.delete_task, conversation_id, task)
    if not deleted:
        return error("VIDEO_ANALYSIS_ERROR", "删除失败（任务可能正在处理中）", status=500)
    return ok({"task": task, "deleted": True})
