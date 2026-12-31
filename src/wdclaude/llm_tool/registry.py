"""工具注册表与提供者接口（Computer Use 解耦层，设计稿第七章第 1 节）。

唯一新增的架构扩展点：
- 提供者给出 (a) 工具描述清单与参数 schema，(b) 执行函数（返回与现有
  execute_code_tool 一致的 dict 形状）。
- 内建 XML 工具是「已知提供者」（走的仍是原 tool_executor 代码路径，零改动）。
- Computer Use 是第二个提供者，只有 computer_use.enabled=true 时才注册。

本模块不 import tool_executor（避免循环依赖），内建提供者只做「已知道具登记」，
实际执行仍由 tool_executor.execute_code_tool 完成。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


# 内建工具名清单（与 tool_executor._ALL_XML_TAGS 的语义保持一致，
# 用于分发点判断「是否走原有代码路径」）。
BUILTIN_TOOL_NAMES = frozenset({
    "create", "str_replace", "bash", "done", "todowrite", "file_view",
    "excel_view", "use_skill", "old", "new", "AskUserQuestion",
    "get_file_context", "web_search", "web_fetch", "view_image",
    "image_generate", "video_generate", "video_info", "video_grab",
})


class ToolProvider:
    """工具提供者接口。

    子类实现（或实例注入）以下能力：
    - name: 提供者名称（"builtin" / "computer_use"）
    - describe_tools(): 返回工具描述清单（供提示词动态拼装）
    - execute(tool_name, params): 执行工具，返回与 execute_code_tool 一致的 dict
    - available(): 能力是否当前可用（辅助进程启动失败时应返回 False）
    """

    name = "provider"

    def describe_tools(self) -> List[Dict[str, Any]]:
        """返回工具描述清单。默认无工具。"""
        return []

    def execute(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """执行工具，返回 {"role": "...", "content": "..."}。默认不支持。"""
        return {
            "role": "system",
            "content": f"[{tool_name}] [ERROR] 提供者 {self.name} 未实现执行入口",
        }

    def available(self) -> bool:
        """能力是否可用。默认可用。"""
        return True

    def format_prompt_section(self) -> str:
        """工具描述拼装段（供系统提示词动态追加）。

        默认：name + 各工具一行简短说明；提供者可覆写为更丰富的文字。
        computer_use 关闭或未注册时，本段为空字符串（提示词与今天逐字一致）。
        """
        tools = self.describe_tools()
        if not tools:
            return ""
        lines = [f"# 可用工具组: {self.name}"]
        for t in tools:
            desc = t.get("description", "")
            lines.append(f"- {t.get('name')}: {desc}")
        return "\n".join(lines)


class ToolRegistry:
    """工具注册表（模块级单例）。

    - 内建工具默认始终在册（is_builtin 判定，分发点据此走原路径）
    - CU 提供者在 enabled 时才注册（默认关闭 → 注册表为空 → 零行为变化）
    """


    def __init__(self):
        self._providers: Dict[str, ToolProvider] = {}
        self._tool_to_provider: Dict[str, str] = {}
        self._ordered: List[str] = []


    # ---------------- 注册/注销 ----------------
    def register(self, provider: ToolProvider) -> None:
        """注册提供者（同名覆盖：后注册者覆盖先注册者，便于重装）。"""
        if provider is None:
            return
        name = getattr(provider, "name", None) or type(provider).__name__
        if name in self._providers:
            # 覆盖前先清理旧工具映射
            for tool_name, prov_name in list(self._tool_to_provider.items()):
                if prov_name == name:
                    self._tool_to_provider.pop(tool_name, None)
        else:
            self._ordered.append(name)
        self._providers[name] = provider
        # 为提供者暴露的工具建立「工具名 -> 提供者名」映射
        try:
            for t in provider.describe_tools():
                tool_name = t.get("name")
                if tool_name:
                    self._tool_to_provider[tool_name] = name
        except Exception:
            # 描述失败不影响注册（执行时仍可返回错误文本）
            pass


    def unregister(self, name: str) -> None:
        """按提供者名称注销（如关闭 CU 时调用）。"""
        if name not in self._providers:
            return
        self._providers.pop(name, None)
        if name in self._ordered:
            self._ordered.remove(name)
        for tool_name, prov_name in list(self._tool_to_provider.items()):
            if prov_name == name:
                self._tool_to_provider.pop(tool_name, None)


    # ---------------- 查询 ----------------
    @staticmethod
    def is_builtin(tool_name: str) -> bool:
        """工具名是否属于内建工具（分发点据此走原 tool_executor 路径）。"""
        return tool_name in BUILTIN_TOOL_NAMES


    def get_provider_of(self, tool_name: str) -> Optional[ToolProvider]:
        """查找工具名对应的提供者；内建或未注册返回 None。"""
        prov_name = self._tool_to_provider.get(tool_name)
        if prov_name is None:
            return None
        return self._providers.get(prov_name)


    def list_tools(self) -> List[Dict[str, Any]]:
        """列出所有已注册提供者暴露的工具（含提供者标记）。"""
        out: List[Dict[str, Any]] = []
        for prov_name in self._ordered:
            provider = self._providers.get(prov_name)
            if provider is None:
                continue
            try:
                if not provider.available():
                    continue
                tools = provider.describe_tools()
            except Exception:
                continue
            for t in tools:
                item = dict(t)
                item.setdefault("provider", prov_name)
                out.append(item)
        return out


    def build_prompt_section(self) -> str:
        """提示词动态拼装段。

        关键约束：没有任何已注册且可用的提供者时返回空字符串，
        系统提示词与「未引入 CU」时逐字一致。
        """
        if not self._providers:
            return ""
        sections: List[str] = []
        for prov_name in self._ordered:
            provider = self._providers.get(prov_name)
            if provider is None:
                continue
            try:
                if not provider.available():
                    continue
                text = provider.format_prompt_section()
            except Exception:
                continue
            if text and text.strip():
                sections.append(text.strip())
        return "\n\n".join(sections)


    def execute(self, tool_name: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """执行提供者工具。

        返回：
        - None → 未命中任何提供者（调用方应回退到原「未知工具」提示）
        - dict → 提供者返回的标准执行结果（role/content 形状）
        """
        provider = self.get_provider_of(tool_name)
        if provider is None:
            return None
        if not provider.available():
            return {
                "role": "system",
                "content": f"[{tool_name}] [ERROR] 工具提供者当前不可用",
            }
        try:
            return provider.execute(tool_name, params or {})
        except Exception as e:
            return {
                "role": "system",
                "content": f"[{tool_name}] [ERROR] 工具执行异常: {e}",
            }


    def clear(self) -> None:
        """清空注册表（测试隔离用）。"""
        self._providers.clear()
        self._tool_to_provider.clear()
        self._ordered.clear()


# 模块级单例
tool_registry = ToolRegistry()


# ------------------------------------------------------------------
# 惰性引导：按配置决定是否注册 Computer Use 提供者
# ------------------------------------------------------------------
_bootstrap_done = False


def bootstrap_providers(force: bool = False) -> Dict[str, Any]:
    """按配置惰性装配提供者（幂等）。

    只有 computer_use.enabled=true 且平台支持时才注册 CU 提供者；
    关闭或加载失败时注册表为空，主流程行为与今天完全一致。

    Returns:
        dict: {"registered": [...], "skipped": [...]}（仅用于诊断）
    """
    global _bootstrap_done
    if _bootstrap_done and not force:
        return {"registered": [], "skipped": []}
    _bootstrap_done = True

    registered: List[str] = []
    skipped: List[str] = []

    try:
        from wdclaude.utility.config_loader import global_cfg
        cu_cfg = getattr(global_cfg, "computer_use", None)
    except Exception:
        cu_cfg = None

    enabled = bool(getattr(cu_cfg, "enabled", False) and cu_cfg is not None)
    if not enabled:
        skipped.append("computer_use: disabled")
    else:
        try:
            from wdclaude.computer_use.provider import ComputerUseProvider
            provider = ComputerUseProvider(cu_cfg)
            tool_registry.register(provider)
            registered.append(provider.name)
        except Exception as e:
            skipped.append(f"computer_use: {e}")

    # Browser Use（独立开关；注册失败只记录，不影响 CU 与主流程）
    try:
        bu_cfg = getattr(global_cfg, "browser_use", None)
    except Exception:
        bu_cfg = None
    bu_enabled = bool(getattr(bu_cfg, "enabled", False) and bu_cfg is not None)
    if not bu_enabled:
        skipped.append("browser_use: disabled")
    else:
        try:
            from wdclaude.browser_use.provider import BrowserUseProvider
            bu_provider = BrowserUseProvider(bu_cfg)
            tool_registry.register(bu_provider)
            registered.append(bu_provider.name)
        except Exception as e:
            skipped.append(f"browser_use: {e}")

    return {"registered": registered, "skipped": skipped}


def is_provider_tool(tool_name: str) -> bool:
    """工具名是否由已注册提供者（非内建）提供。"""
    return tool_registry.get_provider_of(tool_name) is not None
