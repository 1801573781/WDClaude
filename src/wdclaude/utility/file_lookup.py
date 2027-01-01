"""按裸文件名查找真实文件路径（上传附件、工作区产出等）。

场景：用户在对话里写 "请按照 image.png 修改问题"，前端上传附件时落盘为
``.wdclaude/webui/uploads/<时间戳>_image.png``，原文里的 ``image.png``
只是展示名（裸文件名）。视觉链路 / view_image 要求绝对路径，若不解析会直接
报「图像路径必须为绝对路径」。

解析顺序：
1. 原样路径若已是存在的绝对路径 → 直接返回
2. 在各搜索根下按相对路径查找（工作区、项目根、uploads 等）
3. 在 uploads 目录按「后缀匹配」查找（``<时间戳>_image.png``、``<时间戳>_1_image.png``），
   同名多个时取最新修改的那个
4. 在其它搜索根下按同名文件（大小写不敏感）查找，取最新

找不到返回空字符串（调用方保留原错误提示）。
"""

from __future__ import annotations

from pathlib import Path


def _search_roots() -> list[Path]:
    """返回候选搜索根目录（去重，失败的忽略）。"""

    roots: list[Path] = []
    try:
        from wdclaude.paths import paths

        try:
            roots.append(Path(paths.data_root) / "webui" / "uploads")
        except Exception:  # noqa: BLE001
            pass
        try:
            roots.append(Path(paths.workspace_output_dir))
        except Exception:  # noqa: BLE001
            pass
        try:
            roots.append(Path(paths.output_root_dir))
        except Exception:  # noqa: BLE001
            pass
        try:
            roots.append(Path(paths.workspace))
        except Exception:  # noqa: BLE001
            pass
        try:
            roots.append(Path(paths.b_root))
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass
    try:
        roots.append(Path.cwd())
    except Exception:  # noqa: BLE001
        pass

    seen: set[str] = set()
    result: list[Path] = []
    for root in roots:
        try:
            key = str(root.resolve()).lower()
        except Exception:  # noqa: BLE001
            continue
        if key in seen:
            continue
        seen.add(key)
        result.append(root)
    return result


def _uploads_dir() -> Path | None:
    for root in _search_roots():
        if root.name.lower() == "uploads" and "webui" in str(root).lower():
            return root
    return None


def _latest_match(directory: Path, name_lower: str, suffix_mode: bool) -> str:
    """在目录内查找匹配文件，返回 mtime 最新的绝对路径（找不到返回空串）。"""

    if not directory.is_dir():
        return ""
    best = ""
    best_mtime = -1.0
    try:
        entries = list(directory.iterdir())
    except OSError:
        return ""
    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        fname = entry.name.lower()
        if suffix_mode:
            matched = fname == name_lower or fname.endswith("_" + name_lower)
        else:
            matched = fname == name_lower
        if not matched:
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            mtime = 0.0
        if mtime >= best_mtime:
            best_mtime = mtime
            best = str(entry.resolve())
    return best


def resolve_attachment_path(name: str) -> str:
    """把裸文件名（或相对路径）解析为磁盘上存在的绝对路径。

    Returns:
        绝对路径字符串（正斜杠无关，Windows 由 Path 返回）；找不到返回空串。
    """

    raw = str(name or "").strip().strip('"').strip("'").strip()
    if not raw:
        return ""
    raw = raw.replace("\\", "/")
    try:
        direct = Path(raw)
        if direct.is_absolute() and direct.is_file():
            return str(direct)
    except (OSError, ValueError):
        pass

    roots = _search_roots()

    # 1) 相对路径逐根拼接（例如 "uploads/image.png" 或 "tmp_output/x.png"）
    for root in roots:
        try:
            cand = (root / raw).resolve()
            if cand.is_file():
                return str(cand)
        except (OSError, ValueError):
            continue

    base = raw.rsplit("/", 1)[-1]
    base_lower = base.lower()
    if not base_lower:
        return ""

    # 2) uploads 目录：允许时间戳前缀（<ts>_image.png、<ts>_1_image.png）
    uploads = _uploads_dir()
    if uploads is not None:
        hit = _latest_match(uploads, base_lower, suffix_mode=True)
        if hit:
            return hit

    # 3) 其它搜索根：同名文件（大小写不敏感）
    for root in roots:
        if root == uploads:
            continue
        hit = _latest_match(root, base_lower, suffix_mode=False)
        if hit:
            return hit

    return ""
