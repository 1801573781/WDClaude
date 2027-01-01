"""设置路由：按用户名读写删除 code_project / workspace 目录配置。

- GET    /api/settings        查询当前用户配置
- POST   /api/settings        保存/修改（字段可单独更新）
- DELETE /api/settings        删除配置（可指定 field 只删单字段）

保存成功后同步到引擎侧（paths 运行时根 + project_root_mgr + ProjectService），
使 code_project 立即成为读写沙箱根，workspace 成为允许访问的第二目录。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Request

from ...utility.dir_settings import settings_store
from .common import current_username, error, ok, require_auth, run_sync

__all__ = ["router"]

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _apply_dirs(code_project: str, workspace: str, username: str = "") -> None:
    """把目录配置同步到引擎与项目服务（失败不阻断保存）。"""

    try:
        from ...paths import set_code_project, set_username, set_workspace  # noqa: F401

        # 空串也要写入：用户删除配置后运行时根必须回到默认（启动目录），
        # 否则旧的 code_project/workspace 会继续生效，界面显示已清空但实际没变。
        set_code_project(code_project)
        set_workspace(workspace)
        if username:
            # 产出目录一级子目录 = 用户名
            set_username(username)
    except Exception:  # noqa: BLE001
        pass
    try:
        from ...utility.llm_api_msg import project_root_mgr

        if code_project:
            project_root_mgr.set_project_root(code_project)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import deps

        if deps.projects is not None:
            if code_project:
                deps.projects.set_project_root(code_project)
            deps.projects.set_extra_root(workspace)
    except Exception:  # noqa: BLE001
        pass


def _pick_directory(initial: str, title: str) -> str:
    """弹出系统目录选择对话框，返回选中的绝对路径（取消/不可用返回空串）。"""

    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception:  # noqa: BLE001
        return ""
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:  # noqa: BLE001
            pass
        try:
            chosen = filedialog.askdirectory(
                initialdir=initial or None,
                title=title or "选择目录",
            )
        finally:
            root.destroy()
    except Exception:  # noqa: BLE001
        return ""
    return str(chosen or "").replace("\\", "/")


@router.post("/pick-dir")
async def pick_dir(request: Request) -> Any:
    """弹出本机目录选择对话框（服务端即本机），返回所选目录路径。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    initial = str((body or {}).get("initial") or "")
    title = str((body or {}).get("title") or "选择目录")
    selected = await run_sync(_pick_directory, initial, title)
    return ok({"path": selected})


@router.get("")
async def get_settings(request: Request) -> Any:
    """查询当前用户的目录配置。"""

    deny = require_auth(request)
    if deny:
        return deny
    username = current_username(request)
    conf = settings_store.get(username)
    conf["settings_ready"] = bool(conf["code_project"] and conf["workspace"])
    return ok(conf)


@router.post("")
async def save_settings(request: Request) -> Any:
    """保存/修改目录配置（未传的字段保持不变）。"""

    deny = require_auth(request)
    if deny:
        return deny
    username = current_username(request)
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    code_project = (body or {}).get("code_project")
    workspace = (body or {}).get("workspace")
    if code_project is not None:
        code_project = str(code_project).strip()
    if workspace is not None:
        workspace = str(workspace).strip()
    if code_project == "" and workspace == "":
        return error("EMPTY_SETTINGS", "请至少填写一个目录", status=400)
    for label, value in (("编码项目目录", code_project), ("工作区目录", workspace)):
        if value and not Path(value).expanduser().is_dir():
            return error("DIR_NOT_FOUND", f"{label}不存在：{value}", status=400)
    conf = settings_store.save(username, code_project=code_project, workspace=workspace)
    await run_sync(
        _apply_dirs, conf.get("code_project", ""), conf.get("workspace", ""), username
    )
    conf["settings_ready"] = bool(conf["code_project"] and conf["workspace"])
    return ok(conf)


@router.delete("")
async def delete_settings(request: Request, field: str = "") -> Any:
    """删除目录配置：field=code_project/workspace 只删该字段，否则全部删除。"""

    deny = require_auth(request)
    if deny:
        return deny
    username = current_username(request)
    conf = settings_store.remove(username, field=field)
    await run_sync(
        _apply_dirs, conf.get("code_project", ""), conf.get("workspace", ""), username
    )
    conf["settings_ready"] = bool(conf["code_project"] and conf["workspace"])
    return ok(conf)
