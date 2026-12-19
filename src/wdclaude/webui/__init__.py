"""WDClaude Web UI 服务层。

复用既有核心能力（QueryLoop / 记忆 / Bug 库 / 工具），
仅通过适配层把「展示」替换为「事件推送」，核心逻辑零改动。

入口：``python -m src.wdclaude --web``
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
