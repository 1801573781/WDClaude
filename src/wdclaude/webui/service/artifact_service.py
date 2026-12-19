"""ArtifactService：产物读取与下载（规格 5.4 / 6.1）。

职责：
- 读取产物内容（文本 / Markdown / JSON / Excel / 图片元信息 / HTML）
- 生成下载响应所需的路径与文件名
- 全部路径经 ProjectService.resolve 做沙箱校验，越界返回 403

Excel 读取复用既有 ``utility/excel_view.py``（若不可用则降级为「仅元信息」）。
"""

from __future__ import annotations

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
            raise FileNotFoundError_(f"产物不存在：{target}")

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
            raise FileNotFoundError_(f"产物不存在：{target}")
        return {
            "path": str(target),
            "name": target.name,
            "size": self._size(target),
            "media_type": _media_type(target.suffix.lower()),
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
    }.get(suffix, "application/octet-stream")
