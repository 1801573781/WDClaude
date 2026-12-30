"""ArtifactService：产物读取与下载（规格 5.4 / 6.1）。

职责：
- 读取产物内容（文本 / Markdown / JSON / Excel / 图片元信息 / HTML）
- 生成下载响应所需的路径与文件名
- 全部路径经 ProjectService.resolve 做沙箱校验，越界返回 403

Excel 读取复用既有 ``utility/excel_view.py``（若不可用则降级为「仅元信息」）。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .project_service import FileNotFoundError_, PathNotAllowedError, ProjectService

__all__ = ["ArtifactService"]


class ArtifactService:
    """产物读取与分发。"""

    def __init__(self, project_service: Optional[ProjectService] = None) -> None:
        self.projects = project_service or ProjectService()

    # ---------- 预览 ----------

    def preview(self, path: str) -> Dict[str, Any]:
        """读取产物并返回前端可直接渲染的结构。"""

        target = self.projects.resolve(path)
        if not target.exists() or target.is_dir():
            raise FileNotFoundError_(f"文件不存在：{target}")

        suffix = target.suffix.lower()
        if suffix in {".xlsx", ".xls"}:
            return self._preview_excel(target)
        if suffix in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}:
            return {
                "path": str(target).replace("\\", "/"),
                "name": target.name,
                "kind": "image",
                "size": self._size(target),
                "content": "",
                "truncated": False,
            }
        if suffix in {".mp4", ".mov", ".webm", ".avi", ".mkv"}:
            return {
                "path": str(target).replace("\\", "/"),
                "name": target.name,
                "kind": "video",
                "size": self._size(target),
                "content": "",
                "truncated": False,
            }
        if suffix in {".pptx", ".ppt", ".docx", ".doc", ".pdf"}:
            # Office / PDF 是二进制文档，按文本读会得到乱码，这里只返回元信息，
            # 前端提示「该类型暂不支持预览，请下载查看」。
            return {
                "path": str(target).replace("\\", "/"),
                "name": target.name,
                "kind": "document",
                "size": self._size(target),
                "content": "",
                "truncated": False,
                "note": "该类型不支持在页面内预览，请点击「打开」或下载查看",
            }
        file_data = self.projects.read_file(str(target))
        file_data.update({"name": target.name})
        return file_data

    def _preview_excel(self, target: Path) -> Dict[str, Any]:
        """Excel 预览：复用 utility.excel_view 的读取逻辑，失败降级为元信息。"""

        base: Dict[str, Any] = {
            "path": str(target).replace("\\", "/"),
            "name": target.name,
            "kind": "excel",
            "size": self._size(target),
            "content": "",
            "truncated": False,
        }
        try:
            from ...utility.excel_view import excel_to_text  # type: ignore

            text = excel_to_text(str(target))
            base["content"] = "" if text is None else str(text)
            return base
        except Exception:  # noqa: BLE001 - 降级：前端可走下载
            base["note"] = "当前环境无法直接解析 Excel，请下载查看"
            return base

    # ---------- 下载 ----------

    def download_info(self, path: str) -> Dict[str, Any]:
        """返回下载所需的绝对路径与文件名（经沙箱校验）。"""

        target = self.projects.resolve(path)
        if not target.exists() or target.is_dir():
            raise FileNotFoundError_(f"文件不存在：{target}")
        return {
            "path": str(target),
            "name": target.name,
            "size": self._size(target),
            "media_type": _media_type(target.suffix.lower()),
        }

    # ---------- 系统打开 ----------

    def open_external(self, path: str, reveal: bool = False) -> Dict[str, Any]:
        """用系统默认程序打开文件，或在资源管理器中定位文件（服务端本机）。"""

        target = self.projects.resolve(path)
        if not target.exists():
            raise FileNotFoundError_(f"文件不存在：{target}")
        if target.is_dir() and not reveal:
            raise FileNotFoundError_(f"目标是目录，不能作为文件打开：{target}")

        if sys.platform.startswith("win"):
            if reveal:
                _popen_detached(["explorer", "/select,", str(target)])
            else:
                os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            args = ["open", "-R", str(target)] if reveal else ["open", str(target)]
            _popen_detached(args)
        else:
            args = ["xdg-open", str(target.parent if reveal else target)]
            _popen_detached(args)
        return {
            "ok": True,
            "path": str(target).replace("\\", "/"),
            "action": "reveal" if reveal else "open",
        }

    # ---------- 列表 ----------

    def list_reports(self, limit: int = 100) -> List[Dict[str, Any]]:
        """列出报告产物（memory_*_report_*.md / bug_extraction_report_*.md 等）。"""

        found: List[Dict[str, Any]] = []
        roots = [self.projects.project_root]
        for root in roots:
            if not root.exists():
                continue
            try:
                candidates = sorted(
                    root.rglob("*report*.md"),
                    key=lambda p: p.stat().st_mtime if p.exists() else 0,
                    reverse=True,
                )
            except OSError:
                continue
            for item in candidates[:limit]:
                found.append(
                    {
                        "name": item.name,
                        "path": str(item).replace("\\", "/"),
                        "size": self._size(item),
                        "kind": "md",
                    }
                )
        return found[:limit]

    @staticmethod
    def _size(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0


def _media_type(suffix: str) -> str:
    return {
        ".md": "text/markdown",
        ".txt": "text/plain",
        ".json": "application/json",
        ".html": "text/html",
        ".csv": "text/csv",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xls": "application/vnd.ms-excel",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
    }.get(suffix, "application/octet-stream")


def _popen_detached(args: List[str]) -> None:
    """以独立进程启动外部程序（不阻塞、不弹控制台窗口）。"""

    flags = 0
    if sys.platform.startswith("win"):
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
    except OSError:
        pass
