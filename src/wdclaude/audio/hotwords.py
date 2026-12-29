"""热词生成（spec 5.3）：从项目目录树/符号表自动生成临时热词。

- 来源：项目目录树缓存（.tree_cache.md）、源码中的函数/类名、配置中的模块名
- 上限由 config.video.hotwords.max_count 控制（混元最多 128 个、带权重）
- 热词版本参与缓存键（列表排序后拼接的短哈希）
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,40}")
_RESERVED = {
    "import", "from", "class", "def", "return", "self", "none", "true", "false",
    "with", "for", "while", "if", "else", "elif", "try", "except", "finally",
    "raise", "pass", "break", "continue", "lambda", "yield", "async", "await",
    "and", "or", "not", "in", "is", "as", "str", "int", "float", "bool", "list",
    "dict", "set", "tuple", "print", "len", "range",
}


def build_hotwords(project_root: str | Path | None = None, *, max_count: int = 128) -> list[str]:
    """收集热词：目录树中的文件/目录名 + 源码标识符（去空格，按出现频次取前 N）。"""
    counts: dict[str, int] = {}

    def _add(word: str, weight: int = 1) -> None:
        w = str(word or "").strip()
        if len(w) < 2 or len(w) > 40:
            return
        if w.lower() in _RESERVED:
            return
        counts[w] = counts.get(w, 0) + weight

    root = Path(str(project_root)) if project_root else None
    if root is not None and root.is_dir():
        # 目录树缓存（文件/目录名）
        for cache_name in (".tree_cache.md",):
            cache_file = root / cache_name
            if cache_file.is_file():
                try:
                    text = cache_file.read_text(encoding="utf-8", errors="ignore")
                    for token in re.findall(r"[A-Za-z_][A-Za-z0-9_.-]{2,40}", text):
                        _add(token.split(".")[0], 1)
                except OSError:
                    pass
        # 源码标识符（限量扫描，避免大项目耗时）
        scanned = 0
        for path in root.rglob("*.py"):
            if scanned > 200:
                break
            if any(part in (".git", "__pycache__", "node_modules", ".wdclaude") for part in path.parts):
                continue
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            scanned += 1
            for ident in _IDENT_RE.findall(content):
                _add(ident, 1)
        # 目录名
        try:
            for child in root.iterdir():
                if child.is_dir():
                    _add(child.name, 2)
        except OSError:
            pass

    # 频次降序，同频按字典序保证确定性（缓存键稳定）
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [w for w, _ in ordered[:max(0, int(max_count))]]


def hotwords_version(hotwords: list[str]) -> str:
    """热词版本短哈希（参与 ASR 缓存键）。"""
    blob = ";".join(sorted(hotwords or []))
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]
