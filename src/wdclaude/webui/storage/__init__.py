"""WebUI 持久化存储。

目录约定（决议 D5）::

    .wdclaude/webui/conversations/<conversation_id>.json   # 对话记录
    .wdclaude/webui/events/<conversation_id>.log           # 事件历史追加日志
    .wdclaude/webui/uploads/                               # 用户上传附件

与 ``logs_root``、记忆系统 ``raw_session_log`` 目录**分离**，
不进入记忆提取源，避免污染 ``/mem extract``。
"""

from __future__ import annotations

import re
from pathlib import Path

__all__ = [
    "repo_root",
    "webui_data_dir",
    "conversations_dir",
    "events_dir",
    "uploads_dir",
    "safe_id",
]

_ID_RE = re.compile(r"[^A-Za-z0-9_\-]")
_ID_MAX = 96

# WDClaude 自身源码/基础设施目录：这些目录下的文件属于项目本身，不作为会话产物
_INTERNAL_TOP_DIRS = {
    "src",
    "frontend",
    "venv",
    ".venv",
    "node_modules",
    ".git",
    ".wdclaude",
    ".idea",
    ".pytest_cache",
    ".ruff_cache",
}


def repo_root() -> Path:
    """返回仓库根目录（本文件位于 <root>/src/wdclaude/webui/storage/__init__.py）。"""

    return Path(__file__).resolve().parents[4]


def webui_data_dir() -> Path:
    """返回 WebUI 数据根目录 ``.wdclaude/webui``。"""

    path = repo_root() / ".wdclaude" / "webui"
    path.mkdir(parents=True, exist_ok=True)
    return path


def conversations_dir() -> Path:
    """返回对话记录目录。"""

    path = webui_data_dir() / "conversations"
    path.mkdir(parents=True, exist_ok=True)
    return path


def events_dir() -> Path:
    """返回事件历史日志目录。"""

    path = webui_data_dir() / "events"
    path.mkdir(parents=True, exist_ok=True)
    return path


def uploads_dir() -> Path:
    """返回上传附件目录。"""

    path = webui_data_dir() / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_id(value: str) -> str:
    """把外部传入的标识符清洗为安全的文件名片段。"""

    cleaned = _ID_RE.sub("_", str(value or "").strip())
    if not cleaned:
        raise ValueError("标识符不能为空")
    return cleaned[:_ID_MAX]


def is_internal_path(path: str) -> bool:
    """路径是否落在 WDClaude 自身源码/运行数据目录下（这类文件不算会话产物）。"""

    import os

    if not str(path or "").strip():
        return False
    try:
        target = Path(os.path.abspath(str(path)))
        rel = target.relative_to(repo_root())
    except (OSError, ValueError):
        return False
    parts = rel.parts
    if not parts:
        return True
    return parts[0].lower() in _INTERNAL_TOP_DIRS


def artifact_key(path: str) -> str:
    """产物路径的去重键（绝对路径 + 正斜杠 + 大小写不敏感）。"""

    import os

    text = str(path or "").strip()
    if not text:
        return ""
    try:
        resolved = os.path.abspath(text)
    except (OSError, ValueError):
        resolved = text
    return resolved.replace("\\", "/").casefold()
