"""ProjectService：项目根、目录树、文件只读浏览（规格 5.5 / 第 9 节）。

所有路径必须通过沙箱校验：
- 允许的根：项目根目录、``allowed_roots.json`` 中声明的根、仓库根。
- 拒绝 ``..`` 穿越与越界访问（返回 403 语义的异常）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..storage import repo_root

__all__ = ["ProjectService", "PathNotAllowedError", "FileNotFoundError_"]

_TEXT_SUFFIXES = {
    ".py", ".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".html", ".htm", ".css", ".js", ".ts", ".tsx", ".jsx", ".csv", ".log", ".bat", ".sh",
    ".xml", ".sql", ".gitignore",
}

_MAX_PREVIEW_BYTES = 512 * 1024
_MAX_TREE_DEPTH = 4
_MAX_TREE_ITEMS = 2000


class PathNotAllowedError(Exception):
    """路径越界（应返回 403）。"""


class FileNotFoundError_(Exception):
    """文件不存在（应返回 404）。"""


class ProjectService:
    """项目与文件只读服务。"""

    def __init__(self, project_root: Optional[str] = None) -> None:
        self._project_root = Path(project_root) if project_root else repo_root()
        self._allowed: List[Path] = []
        # 运行时额外加入的根（如 workspace），_load_allowed_roots 重置后需重新并入
        self._extra_roots: List[Path] = []
        self._load_allowed_roots()

    # ---------- 根目录 ----------

    def _load_allowed_roots(self) -> None:
        roots: List[Path] = [repo_root(), self._project_root]
        candidates = [
            repo_root() / "allowed_roots.json",
            repo_root() / ".wdclaude" / "allowed_roots.json",
        ]
        for path in candidates:
            if not path.exists():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            raw = data.get("allowed_roots") if isinstance(data, dict) else data
            if isinstance(raw, list):
                for item in raw:
                    try:
                        roots.append(Path(str(item)))
                    except Exception:  # noqa: BLE001
                        continue
        resolved: List[Path] = []
        for r in roots:
            try:
                resolved.append(r.resolve())
            except Exception:  # noqa: BLE001
                continue
        for extra in self._extra_roots:
            if extra not in resolved:
                resolved.append(extra)
        self._allowed = resolved

    @property
    def project_root(self) -> Path:
        return self._project_root

    def set_project_root(self, path: str) -> Dict[str, Any]:
        """设置项目根（等价 /init --proj_root，需目录存在）。"""

        target = Path(path)
        if not target.exists() or not target.is_dir():
            raise FileNotFoundError_(f"目录不存在：{path}")
        self._project_root = target.resolve()
        self._load_allowed_roots()
        return {"ok": True, "project_root": str(self._project_root)}

    def set_extra_root(self, path: str) -> Dict[str, Any]:
        """替换运行时额外根（workspace）：清空旧的，再设置新的（空串表示清空）。"""

        self._extra_roots = []
        if not str(path or "").strip():
            self._load_allowed_roots()
            return {"ok": True, "path": ""}
        return self.add_root(path)

    def add_root(self, path: str) -> Dict[str, Any]:
        """把第二个目录（workspace）加入允许访问的根（需目录存在）。"""

        target = Path(path)
        if not target.exists() or not target.is_dir():
            return {"ok": False, "path": path}
        resolved = target.resolve()
        if resolved not in self._allowed:
            self._allowed.append(resolved)
        if resolved not in self._extra_roots:
            self._extra_roots.append(resolved)
        return {"ok": True, "path": str(resolved)}

    # ---------- 沙箱校验 ----------

    def resolve(self, raw_path: str) -> Path:
        """把外部传入路径解析为绝对路径并校验是否在允许范围内。"""

        text = str(raw_path or "").strip()
        if not text:
            raise PathNotAllowedError("路径不能为空")
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = self._project_root / candidate
        try:
            resolved = candidate.resolve()
        except Exception as exc:  # noqa: BLE001
            raise PathNotAllowedError(f"路径解析失败：{exc}") from exc
        for root in self._allowed:
            try:
                resolved.relative_to(root)
                return resolved
            except ValueError:
                continue
        raise PathNotAllowedError(f"路径越界（不在允许的根目录内）：{resolved}")

    # ---------- 目录树 ----------

    def tree(self, path: Optional[str] = None, depth: int = _MAX_TREE_DEPTH) -> Dict[str, Any]:
        """返回目录树（懒加载建议：前端可按需再次请求子目录）。"""

        base = self.resolve(path) if path else self._project_root
        if not base.exists():
            raise FileNotFoundError_(f"目录不存在：{base}")
        if base.is_file():
            base = base.parent
        depth = max(1, min(int(depth or _MAX_TREE_DEPTH), 8))
        return self._walk(base, depth, counter=[0])

    def _walk(self, directory: Path, depth: int, counter: List[int]) -> Dict[str, Any]:
        node: Dict[str, Any] = {
            "name": directory.name or str(directory),
            "path": str(directory).replace("\\", "/"),
            "type": "dir",
            "children": [],
        }
        if depth <= 0 or counter[0] >= _MAX_TREE_ITEMS:
            return node
        try:
            entries = sorted(directory.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        except OSError:
            return node
        for entry in entries:
            if counter[0] >= _MAX_TREE_ITEMS:
                break
            counter[0] += 1
            if entry.name in {"node_modules", "__pycache__", ".git", ".venv", "dist", "build"}:
                continue
            if entry.is_dir():
                node["children"].append(self._walk(entry, depth - 1, counter))
            else:
                node["children"].append(
                    {
                        "name": entry.name,
                        "path": str(entry).replace("\\", "/"),
                        "type": "file",
                        "size": self._safe_size(entry),
                    }
                )
        return node

    @staticmethod
    def _safe_size(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    # ---------- 文件只读预览 ----------

    def read_file(self, path: str, max_bytes: int = _MAX_PREVIEW_BYTES) -> Dict[str, Any]:
        """只读预览文本文件；图片/Excel 返回元信息。"""

        target = self.resolve(path)
        if not target.exists():
            raise FileNotFoundError_(f"文件不存在：{target}")
        if target.is_dir():
            raise PathNotAllowedError(f"目标是目录，不能作为文件读取：{target}")

        suffix = target.suffix.lower()
        size = self._safe_size(target)
        if suffix in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}:
            return {
                "path": str(target).replace("\\", "/"),
                "kind": "image",
                "size": size,
                "content": "",
                "truncated": False,
            }
        if suffix in {".xlsx", ".xls"}:
            return {
                "path": str(target).replace("\\", "/"),
                "kind": "excel",
                "size": size,
                "content": "",
                "truncated": False,
            }

        truncated = size > max_bytes
        try:
            raw = target.read_bytes()[:max_bytes]
            text = raw.decode("utf-8", errors="replace")
        except OSError as exc:
            raise FileNotFoundError_(f"读取失败：{exc}") from exc

        return {
            "path": str(target).replace("\\", "/"),
            "kind": self._kind_of(suffix),
            "size": size,
            "content": text,
            "truncated": truncated,
        }

    @staticmethod
    def _kind_of(suffix: str) -> str:
        if suffix == ".md":
            return "md"
        if suffix in {".json", ".jsonl"}:
            return "json"
        if suffix in {".yaml", ".yml", ".toml", ".ini", ".cfg"}:
            return "config"
        if suffix in {".html", ".htm"}:
            return "html"
        if suffix in {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".c", ".cpp"}:
            return "code"
        if suffix in _TEXT_SUFFIXES:
            return "text"
        return "binary"
