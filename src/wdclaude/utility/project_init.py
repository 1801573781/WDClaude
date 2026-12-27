"""启动时自动执行 /init：生成/增量刷新项目工程树与文件概述缓存。

CLI 与 Web UI 启动时都会调用本函数，确保 `.wdclaude/init/<转义root>/.tree_cache.md`
存在；随后 LLMAPIMessage 初始化时会自动把该目录树注入 LLM 上下文。
"""
from __future__ import annotations

from pathlib import Path

from wdclaude.paths import paths as _paths


def resolve_project_root(root_path=None) -> Path:
    """确定当前应执行 /init 的项目根目录（优先显式参数，其次 project_root_mgr，最后 code_project）。"""
    if root_path:
        return Path(root_path).expanduser().resolve()
    try:
        from wdclaude.utility.llm_api_msg import project_root_mgr
        if project_root_mgr.project_root is not None:
            return Path(project_root_mgr.project_root).expanduser().resolve()
    except Exception:
        pass
    return Path(_paths.code_project).expanduser().resolve()


def auto_init_project(root_path=None, mode: str = "init", silent: bool = False) -> bool:
    """启动时自动执行 /init。

    silent=False（默认，CLI 与 Web UI 启动路径一致）：与手动执行 /init 一样
    完整展示扫描提示、任务概览、逐文件清单与执行总结。启动时静默跑 /init
    会让用户长时间看不到任何输出，体验很差，故不再默认静默。
    silent=True：用 Rich capture 屏蔽 /init 的全部输出（仅供需要安静启动的
    场景显式指定）。

    失败只打印警告，不阻断启动（例如模型密钥未配置时文件概述生成失败，
    目录树仍会尽量产出）。
    """
    root = resolve_project_root(root_path)
    if not root.is_dir():
        print(f"[WDClaude] 自动 /init 跳过：目录不存在 {root}")
        return False
    try:
        from wdclaude.cli.tree_visualizer import create_project_tree
        from wdclaude.cli.cli_print import console

        if silent:
            # 用 Rich capture 屏蔽 /init 的逐文件进度输出，保持启动界面简洁
            with console.capture():
                return bool(create_project_tree(root_path=root, mode=mode))
        # CLI 启动：完整展示 /init 输出（与手动执行 /init 一致）
        return bool(create_project_tree(root_path=root, mode=mode))
    except Exception as exc:  # noqa: BLE001
        print(f"[WDClaude] 自动 /init 失败（不阻断启动）：{exc}")
        return False


def load_tree_cache_text(root_path=None) -> str:
    """读取指定项目根的 .tree_cache.md 文本（不存在返回空串）。"""
    root = resolve_project_root(root_path)
    tree_path = _paths.init_dir_for(root) / ".tree_cache.md"
    try:
        if tree_path.is_file():
            return tree_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        pass
    return ""
