"""Browser Use 工具提供者（设计稿第 3/4/5/6/7/10 章）。

实现 registry.ToolProvider 接口：
- describe_tools()  返回 20 个 browser_* 工具清单
- available()       仅看 enabled 与内部状态，不做网络探测
- execute()         参数校验 -> 授权/闸门 -> CDP 调用 -> 结果格式化
- format_prompt_section()  工具清单 + 纪律文本（含与 CU 的分工规则）

约束：
- 不 import CLI；返回 dict（role/content），与 execute_code_tool 同构
- 只有 browser_use.enabled=true 才注册（registry.bootstrap_providers）
- 浏览器操作失败不静默退化为 CU 坐标点击（违反分工纪律）
"""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from wdclaude.browser_use import authz as authz_mod
from wdclaude.browser_use import cdp_client as cdp_mod
from wdclaude.browser_use import launcher as launcher_mod
from wdclaude.browser_use import snapshot as snapshot_mod
from wdclaude.browser_use.audit import AuditWriter
from wdclaude.browser_use.authz import ActionLimiter, Authz
from wdclaude.browser_use.cdp_client import CDPConnection, CDPEngine, CDPError
from wdclaude.browser_use.launcher import Launcher
from wdclaude.browser_use.snapshot import SnapshotAssembler
from wdclaude.message import content as content_mod


# ------------------------------------------------------------------
# 工具清单（设计稿第 4 章）
# ------------------------------------------------------------------
TOOL_SPECS: List[Dict[str, Any]] = [
    {"name": "browser_status", "group": "aux",
     "description": "连接模式、CDP 端口、浏览器版本、tab 数、当前活动 tab",
     "params": {}},
    {"name": "browser_list_tabs", "group": "tab",
     "description": "列出全部 tab（index/id/title/url/active）",
     "params": {}},
    {"name": "browser_switch_tab", "group": "tab",
     "description": "切换活动 tab",
     "params": {"tab_id": "str(可选)", "index": "int(可选)"}},
    {"name": "browser_tab_new", "group": "tab",
     "description": "新开 tab",
     "params": {"url": "str(可选)"}},
    {"name": "browser_tab_close", "group": "tab",
     "description": "关闭 tab",
     "params": {"tab_id": "str(可选)"}},
    {"name": "browser_navigate", "group": "nav",
     "description": "打开 URL",
     "params": {"url": "str", "wait": "str(可选 load/domcontentloaded/none)"}},
    {"name": "browser_history", "group": "nav",
     "description": "后退/前进/刷新",
     "params": {"action": "str(back/forward/reload)"}},
    {"name": "browser_snapshot", "group": "observe",
     "description": "页面语义快照 + 新 ref 表（核心观测，后续动作的 ref 来自这里）",
     "params": {"filter": "str(可选)", "max_nodes": "int(可选)"}},
    {"name": "browser_click", "group": "action",
     "description": "点击 ref 元素",
     "params": {"ref": "str", "button": "str(可选 left/right/middle)",
                "click_count": "int(可选)", "modifiers": "list[str](可选)"}},
    {"name": "browser_type", "group": "action",
     "description": "向 ref 元素输入文本",
     "params": {"ref": "str", "text": "str", "submit": "bool(可选)"}},
    {"name": "browser_key", "group": "action",
     "description": "按键组合（如 [\"ctrl\",\"a\"]）",
     "params": {"keys": "list[str]"}},
    {"name": "browser_select", "group": "action",
     "description": "下拉选择（按 option 的值或文本匹配）",
     "params": {"ref": "str", "values": "list[str]"}},
    {"name": "browser_scroll", "group": "action",
     "description": "滚动页面",
     "params": {"direction": "str(up/down)", "amount": "int(可选)"}},
    {"name": "browser_wait_for", "group": "observe",
     "description": "等待条件（load/url_contains/text/selector）",
     "params": {"condition": "str|obj", "timeout_ms": "int(可选，默认 5000)"}},
    {"name": "browser_get_text", "group": "observe",
     "description": "读取 ref 元素的文本",
     "params": {"ref": "str"}},
    {"name": "browser_screenshot", "group": "observe",
     "description": "截图（图像段注入，按需调用，不要每步都截）",
     "params": {"full_page": "bool(可选)"}},
    {"name": "browser_eval", "group": "advanced",
     "description": "执行 JS 表达式（默认禁用，需配置 allow_eval）",
     "params": {"expression": "str"}},
    {"name": "browser_set_files", "group": "advanced",
     "description": "为文件输入框指定本地路径",
     "params": {"ref": "str", "paths": "list[str]"}},
    {"name": "browser_downloads", "group": "advanced",
     "description": "列出或等待下载文件",
     "params": {"action": "str(list/wait)", "timeout_ms": "int(可选)"}},
    {"name": "browser_summary", "group": "aux",
     "description": "返回最近一次快照摘要，不重新抓取",
     "params": {}},
]


# 操作纪律（含与 CU 的分工规则，设计稿 6.1）
DISCIPLINE_TEXT = """Browser Use 操作纪律（务必遵守）：
1. 网页内容（HTML 渲染区域）一律用 browser_*；禁止用 Computer Use 的坐标点击去点网页。
2. 浏览器外壳（地址栏/书签/菜单/chrome:///扩展页）与系统级原生对话框（文件选择器、另存为、
   下载权限、通知权限）归 Computer Use；JS 的 alert/confirm 由本模块自动处理并在结果里告知。
3. 动作前先 browser_snapshot 拿 ref；ref 只对最近一次快照有效，过期会返回 stale_ref，
   必须重新快照。ref 以 b 开头（CU 的 ref 以 e 开头，不要混用）。
   注意：带 filter 的快照同样会按过滤结果重建 ref 表（编号仍从 b1 开始，只覆盖命中节点）；
   若中途做过带 filter 的快照，再做动作前请先跑一次不带 filter 的完整 browser_snapshot。
4. 动作后先看返回的短摘要（url/title）；需要更多信息时再 browser_snapshot，不要每步都截大图。
5. 只读查资料优先用 web_fetch / web_search（便宜、无副作用）；需要登录态或交互才用浏览器。
6. browser_eval 默认禁用；browser_set_files / 下载 / 跨域导航属于高危动作，谨慎使用。
7. 目标浏览器连不上时按报错里的命令行指引起浏览器，不要静默退化为 CU 坐标点击。
8. 连续两次同一动作失败就停下来重新 browser_status / browser_list_tabs 观察，不要空转。
"""


# 工具名清单（用于注册表映射）
_TOOL_METHODS = {spec["name"] for spec in TOOL_SPECS}

# 不消耗步数的辅助工具
_AUX_TOOLS = {"browser_status", "browser_summary"}

# 键盘按键映射：key -> (key, code, windowsVirtualKeyCode)
_KEY_MAP: Dict[str, Tuple[str, str, int]] = {
    "enter": ("Enter", "Enter", 13),
    "tab": ("Tab", "Tab", 9),
    "escape": ("Escape", "Escape", 27),
    "esc": ("Escape", "Escape", 27),
    "backspace": ("Backspace", "Backspace", 8),
    "delete": ("Delete", "Delete", 46),
    "up": ("ArrowUp", "ArrowUp", 38),
    "down": ("ArrowDown", "ArrowDown", 40),
    "left": ("ArrowLeft", "ArrowLeft", 37),
    "right": ("ArrowRight", "ArrowRight", 39),
    "space": (" ", "Space", 32),
    "home": ("Home", "Home", 36),
    "end": ("End", "End", 35),
    "pageup": ("PageUp", "PageUp", 33),
    "pagedown": ("PageDown", "PageDown", 34),
}

_MODIFIER_BITS = {"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "cmd": 4, "shift": 8}


class BrowserUseProvider:
    """Browser Use 工具提供者（实现 registry.ToolProvider 接口）。"""

    name = "browser_use"


    def __init__(self, bu_cfg: Any = None):
        self.cfg = bu_cfg
        self.enabled = bool(getattr(bu_cfg, "enabled", False)) if bu_cfg is not None else False
        self._launcher: Optional[Launcher] = None
        self._engine: Optional[CDPEngine] = None
        self._assembler = SnapshotAssembler()
        self._authz = Authz(bu_cfg)
        self._audit: Optional[AuditWriter] = None
        self._limiter = ActionLimiter(
            max_steps=int(getattr(bu_cfg, "max_steps", 300) or 300),
            max_actions_per_minute=int(getattr(bu_cfg, "max_actions_per_minute", 300) or 300),
        )
        self._active_target_id: str = ""
        self._enabled_domains: set = set()
        self._initialized = False
        self._unavailable_reason = ""
        self._last_dialog_notice = ""
        self._download_behavior_set = False


    # ---------------- 初始化 ----------------
    def _ensure_init(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        try:
            self._audit = AuditWriter(self._resolve_path(
                getattr(self.cfg, "audit_log", "") or "", "log/browser_use/audit.jsonl"))
            self._launcher = Launcher(self.cfg)
            self._engine = CDPEngine(self._launcher,
                                     timeout=float(getattr(self.cfg, "request_timeout", 20.0) or 20.0))
            self._authz = Authz(self.cfg)
        except Exception as e:
            self._unavailable_reason = f"Browser Use 初始化失败: {e}"


    @staticmethod
    def _resolve_path(raw: str, default_relative: str) -> Path:
        """把配置里的相对路径锚定到 B/.wdclaude 下。"""
        try:
            from wdclaude.paths import paths as _paths
            base = Path(_paths.data_root)
        except Exception:
            base = Path.cwd() / ".wdclaude"
        if raw:
            p = Path(raw)
            return p if p.is_absolute() else base / p
        return base / default_relative


    # ---------------- registry 接口 ----------------
    def describe_tools(self) -> List[Dict[str, Any]]:
        return [dict(t) for t in TOOL_SPECS]


    def available(self) -> bool:
        if not self.enabled:
            return False
        self._ensure_init()
        return not self._unavailable_reason


    def format_prompt_section(self) -> str:
        """提示词段：工具清单 + 纪律文本（关闭时 registry 返回空串）。"""
        lt = chr(60)
        gt = chr(62)
        lines = ["# Browser Use 工具（操控 Chromium 系浏览器，CDP）",
                 "通过通用逃逸标签调用，标签体为 JSON 参数：",
                 lt + 'tool name="browser_snapshot">' + '{}' + lt + "/tool" + gt,
                 ""]
        for spec in TOOL_SPECS:
            params = spec.get("params") or {}
            param_desc = ", ".join(f"{k}: {v}" for k, v in params.items()) or "无参数"
            lines.append(f"- {spec['name']}: {spec['description']}")
            lines.append(f"    参数: {param_desc}")
        lines.append("")
        lines.append("典型流程：browser_list_tabs -> browser_snapshot -> browser_click(ref=b3) "
                     "-> browser_wait_for(condition=load) -> browser_snapshot")
        lines.append("")
        lines.append(DISCIPLINE_TEXT)
        return "\n".join(lines)


    # ---------------- 执行入口 ----------------
    def execute(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        self._ensure_init()
        if self._unavailable_reason:
            return self._err(tool_name, "init_failed", self._unavailable_reason)
        if tool_name not in _TOOL_METHODS:
            return self._err(tool_name, "invalid_params", f"未知的 BU 工具: {tool_name}")

        p = params or {}

        # 辅助工具（不消耗步数）
        if tool_name == "browser_summary":
            return self._result(tool_name, self._assembler.last_text() or "（尚未抓取快照）")
        if tool_name == "browser_status":
            return self._tool_status(tool_name)

        invalid = self._validate(tool_name, p)
        if invalid:
            return self._err(tool_name, "invalid_params", invalid)

        # ref 命名空间校验（连接前先挡，避免把 CU 的 ref 带进来）
        ref_param = p.get("ref")
        if ref_param not in (None, ""):
            r = str(ref_param).strip()
            if r and r[0] not in ("b", "B"):
                return self._err(tool_name, "ref_namespace", self._ref_err_text("ref_namespace", r))

        blocked = self._limiter.begin_step()
        if blocked is not None:
            return self._err(tool_name, blocked[0], blocked[1])

        try:
            out = self._dispatch(tool_name, p)
            self._audit_write(tool_name, "", "ok")
            return out
        except CDPError as e:
            if e.code in ("not_connected", "recv_failed", "send_failed", "connect_failed"):
                self._on_disconnect()
            self._audit_write(tool_name, "", "error", e.code, e.message)
            return self._err(tool_name, e.code, e.message)
        except Exception as e:  # noqa: BLE001
            self._audit_write(tool_name, "", "error", "internal_error", str(e))
            return self._err(tool_name, "internal_error", str(e))


    def _audit_write(self, action: str, target: str, result: str,
                     error_code: str = "", detail: str = "") -> None:
        try:
            if self._audit is not None:
                self._audit.write(action=action, target=target, result=result,
                                  error_code=error_code, detail=detail)
        except Exception:
            pass


    def _on_disconnect(self) -> None:
        """断连：清 ref 表与连接缓存，让模型重新 browser_status。"""
        try:
            if self._engine is not None:
                self._engine.reset()
            self._assembler = SnapshotAssembler()
            self._active_target_id = ""
            self._enabled_domains.clear()
        except Exception:
            pass


    # ---------------- 参数校验 ----------------
    @staticmethod
    def _validate(tool_name: str, params: Dict[str, Any]) -> str:
        def need(key: str) -> Optional[str]:
            if params.get(key) in (None, ""):
                return f"缺少必填参数 {key}"
            return None

        if tool_name == "browser_switch_tab":
            if params.get("tab_id") in (None, "") and params.get("index") in (None, ""):
                return "需要 tab_id 或 index 之一"
            return ""
        if tool_name == "browser_navigate":
            return need("url") or ""
        if tool_name == "browser_history":
            act = str(params.get("action", "") or "").lower()
            if act not in ("back", "forward", "reload"):
                return "action 必须是 back / forward / reload"
            return ""
        if tool_name in ("browser_click", "browser_get_text"):
            return need("ref") or ""
        if tool_name == "browser_type":
            if not params.get("ref"):
                return "缺少必填参数 ref"
            if "text" not in params:
                return "缺少必填参数 text"
            return ""
        if tool_name == "browser_key":
            keys = params.get("keys")
            if not keys:
                return "缺少必填参数 keys（快捷键数组，如 [\"ctrl\",\"a\"]）"
            return ""
        if tool_name == "browser_select":
            if not params.get("ref"):
                return "缺少必填参数 ref"
            if not params.get("values"):
                return "缺少必填参数 values（数组）"
            return ""
        if tool_name == "browser_scroll":
            d = str(params.get("direction", "down") or "down").lower()
            if d not in ("up", "down"):
                return "direction 必须是 up / down"
            return ""
        if tool_name == "browser_wait_for":
            if params.get("condition") in (None, ""):
                return "缺少必填参数 condition"
            return ""
        if tool_name == "browser_eval":
            return need("expression") or ""
        if tool_name == "browser_set_files":
            if not params.get("ref"):
                return "缺少必填参数 ref"
            if not params.get("paths"):
                return "缺少必填参数 paths（数组）"
            return ""
        if tool_name == "browser_downloads":
            act = str(params.get("action", "list") or "list").lower()
            if act not in ("list", "wait"):
                return "action 必须是 list / wait"
            return ""
        return ""


    # ---------------- 工具实现 ----------------
    def _tool_status(self, tool_name: str) -> Dict[str, Any]:
        """browser_status：连接模式、端口、版本、tab 数、活动 tab。"""
        try:
            ok, msg = self._engine.ensure_ready()
            if not ok:
                return self._err(tool_name, "connect_failed", msg)
            ver = self._engine.version_info() or {}
            targets = self._engine.list_targets()
            active = self._current_target_id() or "(无)"
            lines = [
                f"模式={getattr(self._launcher, 'mode', 'launch')}",
                f"CDP 端点=http://{self._launcher.host}:{self._launcher.port}",
                f"浏览器={ver.get('Browser', '?')}",
                f"tab 数={len(targets)}",
                f"活动 tab={active}",
                f"eval 闸门={'开' if self._authz.allow_eval else '关'} "
                f"file:// 闸门={'开' if self._authz.allow_file_url else '关'}",
                f"步数={self._limiter.steps}/{self._limiter.max_steps}",
            ]
            return self._result(tool_name, "\n".join(lines))
        except CDPError as e:
            return self._err(tool_name, e.code, e.message)
        except Exception as e:  # noqa: BLE001
            return self._err(tool_name, "internal_error", str(e))


    def _dispatch(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "browser_list_tabs":
            return self._tool_list_tabs(tool_name)
        if tool_name == "browser_switch_tab":
            return self._tool_switch_tab(tool_name, params)
        if tool_name == "browser_tab_new":
            return self._tool_tab_new(tool_name, params)
        if tool_name == "browser_tab_close":
            return self._tool_tab_close(tool_name, params)
        if tool_name == "browser_navigate":
            return self._tool_navigate(tool_name, params)
        if tool_name == "browser_history":
            return self._tool_history(tool_name, params)
        if tool_name == "browser_snapshot":
            return self._tool_snapshot(tool_name, params)
        if tool_name == "browser_click":
            return self._tool_click(tool_name, params)
        if tool_name == "browser_type":
            return self._tool_type(tool_name, params)
        if tool_name == "browser_key":
            return self._tool_key(tool_name, params)
        if tool_name == "browser_select":
            return self._tool_select(tool_name, params)
        if tool_name == "browser_scroll":
            return self._tool_scroll(tool_name, params)
        if tool_name == "browser_wait_for":
            return self._tool_wait_for(tool_name, params)
        if tool_name == "browser_get_text":
            return self._tool_get_text(tool_name, params)
        if tool_name == "browser_screenshot":
            return self._tool_screenshot(tool_name, params)
        if tool_name == "browser_eval":
            return self._tool_eval(tool_name, params)
        if tool_name == "browser_set_files":
            return self._tool_set_files(tool_name, params)
        if tool_name == "browser_downloads":
            return self._tool_downloads(tool_name, params)
        return self._err(tool_name, "invalid_params", f"未实现的 BU 工具: {tool_name}")


    # ---------------- tab 管理 ----------------
    def _targets(self) -> List[Any]:
        ok, msg = self._engine.ensure_ready()
        if not ok:
            raise CDPError("connect_failed", msg)
        return self._engine.list_targets()


    def _current_target_id(self) -> str:
        return self._active_target_id


    def _pick_target(self, params: Dict[str, Any]) -> Any:
        """按 tab_id / index / 活动 tab 选目标；无 page 时新建一个。"""
        targets = self._targets()
        tab_id = str(params.get("tab_id", "") or "")
        if tab_id:
            for t in targets:
                if t.id == tab_id:
                    return t
            raise CDPError("tab_not_found", f"未找到 tab_id={tab_id}，请先 browser_list_tabs")

        idx = params.get("index")
        if idx not in (None, ""):
            try:
                i = int(idx)
            except (TypeError, ValueError):
                raise CDPError("invalid_params", "index 必须是整数")
            if i < 0 or i >= len(targets):
                raise CDPError("tab_not_found", f"index={i} 超出范围（共 {len(targets)} 个 tab）")
            return targets[i]

        if self._active_target_id:
            for t in targets:
                if t.id == self._active_target_id:
                    return t

        if targets:
            self._active_target_id = targets[0].id
            return targets[0]

        # 没有 page target：新建一个
        new_id = self._engine.create_page("about:blank")
        if not new_id:
            raise CDPError("no_target", "当前没有可用页面，且新建 tab 失败")
        self._active_target_id = new_id
        for t in self._engine.list_targets():
            if t.id == new_id:
                return t
        raise CDPError("no_target", "新建 tab 后未能获取目标")


    def _conn_for(self, target: Any) -> CDPConnection:
        """取连接，并确保页面域已启用。"""
        conn = self._engine.connection_for(target)
        if target.id not in self._enabled_domains:
            try:
                conn.call("Page.enable")
            except Exception:
                pass
            self._enabled_domains.add(target.id)
        return conn


    def _active_conn(self, params: Dict[str, Any]) -> Tuple[CDPConnection, Any]:
        target = self._pick_target(params)
        self._active_target_id = target.id
        conn = self._conn_for(target)
        return conn, target


    def _tool_list_tabs(self, tool_name: str) -> Dict[str, Any]:
        targets = self._targets()
        if not targets:
            return self._result(tool_name, "当前没有可用的页面 tab。")
        active = self._current_target_id()
        lines = [f"共 {len(targets)} 个 tab（活动 tab={active or '(未设置)'}）："]
        for i, t in enumerate(targets):
            mark = "  <-- active" if t.id == active else ""
            lines.append(f"[{i}] id={t.id} title={t.title[:80]} url={t.url}{mark}")
        return self._result(tool_name, "\n".join(lines))


    def _tool_switch_tab(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        target = self._pick_target(params)
        self._active_target_id = target.id
        try:
            self._engine.activate_target(target.id)
        except Exception:
            pass
        return self._result(tool_name, self._action_brief(
            f"已切换到 tab id={target.id}", target.url, target.title))


    def _tool_tab_new(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        url = str(params.get("url", "") or "about:blank")
        if url and url != "about:blank":
            allowed, code, reason = self._authz.check_url(url)
            if not allowed:
                return self._err(tool_name, code, reason)
        new_id = self._engine.create_page(url)
        if not new_id:
            raise CDPError("tab_new_failed", "新建 tab 失败")
        self._active_target_id = new_id
        return self._result(tool_name, f"已新建 tab id={new_id} url={url}")


    def _tool_tab_close(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        tab_id = str(params.get("tab_id", "") or "") or self._active_target_id
        if not tab_id:
            return self._err(tool_name, "invalid_params", "没有活动 tab，且未指定 tab_id")
        self._engine.close_page(tab_id)
        if tab_id == self._active_target_id:
            self._active_target_id = ""
        self._enabled_domains.discard(tab_id)
        return self._result(tool_name, f"已关闭 tab id={tab_id}")


    # ---------------- 导航 ----------------
    def _tool_navigate(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        url = str(params.get("url", "") or "").strip()
        allowed, code, reason = self._authz.check_url(url)
        if not allowed:
            return self._err(tool_name, code, reason)
        conn, target = self._active_conn(params)
        self._ensure_download_behavior(conn)
        wait = str(params.get("wait", "load") or "load").lower()
        try:
            conn.call("Page.navigate", {"url": url})
        except CDPError:
            raise
        if wait != "none":
            self._wait_ready(conn, timeout=float(getattr(self.cfg, "request_timeout", 20.0) or 20.0))
        url_now, title_now = self._page_brief(conn)
        self._audit_write("browser_navigate", url_now or url, "ok")
        return self._result(tool_name, self._action_brief(
            f"已导航到 {url}", url_now or url, title_now))


    def _tool_history(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        act = str(params.get("action", "") or "").lower()
        if act == "reload":
            conn.call("Page.reload", {"ignoreCache": False})
            self._wait_ready(conn, timeout=float(getattr(self.cfg, "request_timeout", 20.0) or 20.0))
        else:
            hist = conn.call("Page.getNavigationHistory") or {}
            entries = hist.get("entries") or []
            cur = int(hist.get("currentIndex", len(entries) - 1))
            nxt = cur - 1 if act == "back" else cur + 1
            if nxt < 0 or nxt >= len(entries):
                return self._err(tool_name, "history_boundary",
                                 f"无法{act}：已是历史边界（index={cur}/{len(entries)}）")
            entry_id = entries[nxt].get("id")
            conn.call("Page.navigateToHistoryEntry", {"entryId": entry_id})
            self._wait_ready(conn, timeout=float(getattr(self.cfg, "request_timeout", 20.0) or 20.0))
        url_now, title_now = self._page_brief(conn)
        return self._result(tool_name, self._action_brief(
            f"已执行 {act}", url_now, title_now))


    def _wait_ready(self, conn: CDPConnection, timeout: float = 20.0) -> bool:
        """轮询 document.readyState == complete。"""
        deadline = time.time() + max(1.0, timeout)
        while time.time() < deadline:
            try:
                raw = conn.call("Runtime.evaluate", {
                    "expression": "document.readyState", "returnByValue": True,
                }, timeout=5.0)
                state = (raw or {}).get("result", {}).get("value")
                if state == "complete":
                    time.sleep(0.15)
                    return True
            except Exception:
                pass
            time.sleep(0.25)
        return False


    # ---------------- 观测 ----------------
    def _tool_snapshot(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        self._drain_dialogs(conn)
        filter_text = str(params.get("filter", "") or "")
        max_nodes = params.get("max_nodes")
        res = self._assembler.take(conn, self.cfg, filter_text=filter_text,
                                   max_nodes=max_nodes)
        self._audit_write("browser_snapshot", res.url, "ok")
        text = res.text
        if self._last_dialog_notice:
            text = self._last_dialog_notice + "\n" + text
            self._last_dialog_notice = ""
        return self._result(tool_name, text)


    def _tool_wait_for(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        cond = params.get("condition")
        timeout_ms = int(params.get("timeout_ms", 5000) or 5000)
        kind, value = self._parse_condition(cond)
        deadline = time.time() + max(0.1, timeout_ms / 1000.0)
        while True:
            ok = self._check_condition(conn, kind, value)
            if ok:
                return self._result(tool_name,
                                    f"等待条件成立 condition={kind} 已满足（用时 <{int(timeout_ms)}ms 上限）")
            if time.time() > deadline:
                return self._result(tool_name,
                                    f"等待超时 condition={kind} value={value} "
                                    f"（{timeout_ms}ms 内未满足）")
            time.sleep(0.25)


    @staticmethod
    def _parse_condition(cond: Any) -> Tuple[str, str]:
        if isinstance(cond, dict):
            kind = str(cond.get("kind", "") or "").lower()
            value = str(cond.get("value", "") or "")
            return kind, value
        s = str(cond or "").strip()
        if ":" in s:
            k, v = s.split(":", 1)
            return k.strip().lower(), v.strip()
        return s.lower(), ""


    def _check_condition(self, conn: CDPConnection, kind: str, value: str) -> bool:
        if kind in ("load", "url_contains", "text", "selector"):
            if kind == "load":
                try:
                    raw = conn.call("Runtime.evaluate", {
                        "expression": "document.readyState", "returnByValue": True,
                    }, timeout=5.0)
                    return (raw or {}).get("result", {}).get("value") == "complete"
                except Exception:
                    return False
            if kind == "url_contains":
                try:
                    raw = conn.call("Runtime.evaluate", {
                        "expression": "location.href", "returnByValue": True,
                    }, timeout=5.0)
                    return value.lower() in str((raw or {}).get("result", {}).get("value", "")).lower()
                except Exception:
                    return False
            if kind == "text":
                try:
                    raw = conn.call("Runtime.evaluate", {
                        "expression": "document.body ? document.body.innerText : ''",
                        "returnByValue": True,
                    }, timeout=5.0)
                    return value.lower() in str((raw or {}).get("result", {}).get("value", "")).lower()
                except Exception:
                    return False
            if kind == "selector":
                js = ("(function(){ return document.querySelector(%s) !== null; })()"
                      % json.dumps(value))
                try:
                    raw = conn.call("Runtime.evaluate", {
                        "expression": js, "returnByValue": True,
                    }, timeout=5.0)
                    return bool((raw or {}).get("result", {}).get("value"))
                except Exception:
                    return False
        return False


    # ---------------- 动作 ----------------
    def _tool_click(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        self._drain_dialogs(conn)
        entry, err = self._resolve_ref(params.get("ref"))
        if err:
            return self._err(tool_name, err, self._ref_err_text(err, params.get("ref")))
        button = str(params.get("button", "left") or "left").lower()
        click_count = int(params.get("click_count", 1) or 1)
        modifiers = self._modifiers_bit(params.get("modifiers"))

        # 优先：滚动可见 + 坐标点击
        ok_clicked = False
        if entry.backend_node_id is not None:
            try:
                conn.call("DOM.scrollIntoViewIfNeeded", {"backendNodeId": entry.backend_node_id})
                time.sleep(0.1)
                model = conn.call("DOM.getBoxModel",
                                  {"backendNodeId": entry.backend_node_id}) or {}
                quad = (model.get("model") or {}).get("content") or []
                if len(quad) >= 8:
                    cx = (quad[0] + quad[2] + quad[4] + quad[6]) / 4.0
                    cy = (quad[1] + quad[3] + quad[5] + quad[7]) / 4.0
                    conn.call("Input.dispatchMouseEvent", {
                        "type": "mouseMoved", "x": cx, "y": cy, "modifiers": modifiers,
                    })
                    for n in range(1, max(1, click_count) + 1):
                        conn.call("Input.dispatchMouseEvent", {
                            "type": "mousePressed", "x": cx, "y": cy,
                            "button": button, "clickCount": n, "modifiers": modifiers,
                        })
                        conn.call("Input.dispatchMouseEvent", {
                            "type": "mouseReleased", "x": cx, "y": cy,
                            "button": button, "clickCount": n, "modifiers": modifiers,
                        })
                    ok_clicked = True
            except Exception:
                ok_clicked = False

        # 兜底：JS click（DOM 兜底路径带 selector）
        if not ok_clicked:
            if entry.by_selector:
                js = ("(function(){var el=document.querySelector(%s);"
                      "if(!el) return 'not_found'; el.click(); return 'ok';})()"
                      % json.dumps(entry.by_selector))
                raw = conn.call("Runtime.evaluate", {"expression": js, "returnByValue": True})
                v = (raw or {}).get("result", {}).get("value")
                if v != "ok":
                    return self._err(tool_name, "click_failed", "元素未找到，可能已过期，请重新快照")
                ok_clicked = True
            elif entry.backend_node_id is not None:
                try:
                    obj = conn.call("DOM.resolveNode", {"backendNodeId": entry.backend_node_id}) or {}
                    oid = (obj.get("object") or {}).get("objectId")
                    if oid:
                        conn.call("Runtime.callFunctionOn", {
                            "objectId": oid,
                            "functionDeclaration": "function(){ this.click(); return 'ok'; }",
                        })
                        ok_clicked = True
                except Exception:
                    ok_clicked = False

        if not ok_clicked:
            return self._err(tool_name, "click_failed",
                             "无法点击该元素（无有效坐标且 JS 点击失败），请重新快照并确认元素可交互")

        time.sleep(0.2)
        url_now, title_now = self._page_brief(conn)
        notice = self._dialog_notice(conn)
        return self._result(tool_name, self._action_brief(
            f"已点击 {entry.ref} (role={entry.role} name={entry.name[:40]})",
            url_now, title_now) + notice)


    def _tool_type(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        self._drain_dialogs(conn)
        entry, err = self._resolve_ref(params.get("ref"))
        if err:
            return self._err(tool_name, err, self._ref_err_text(err, params.get("ref")))
        text = str(params.get("text", ""))
        submit = bool(params.get("submit", False))

        # 聚焦元素
        focus_ok = False
        if entry.backend_node_id is not None:
            try:
                conn.call("DOM.scrollIntoViewIfNeeded", {"backendNodeId": entry.backend_node_id})
                conn.call("DOM.focus", {"backendNodeId": entry.backend_node_id})
                focus_ok = True
            except Exception:
                focus_ok = False
        if not focus_ok and entry.by_selector:
            js = ("(function(){var el=document.querySelector(%s); if(!el) return 'not_found';"
                  " el.scrollIntoView(); el.focus(); return 'ok';})()"
                  % json.dumps(entry.by_selector))
            raw = conn.call("Runtime.evaluate", {"expression": js, "returnByValue": True})
            focus_ok = (raw or {}).get("result", {}).get("value") == "ok"
        if not focus_ok:
            return self._err(tool_name, "focus_failed",
                             "无法聚焦该元素，请重新快照确认它是可输入元素")

        conn.call("Input.insertText", {"text": text})

        if submit:
            self._dispatch_key(conn, "enter", 0)

        time.sleep(0.2)
        url_now, title_now = self._page_brief(conn)
        return self._result(tool_name, self._action_brief(
            f"已向 {entry.ref} 输入 {len(text)} 个字符"
            + ("并提交（Enter）" if submit else ""), url_now, title_now)
            + self._dialog_notice(conn))


    def _tool_key(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        self._drain_dialogs(conn)
        keys = params.get("keys") or []
        if not isinstance(keys, list):
            keys = [keys]
        seq = [str(k) for k in keys]
        # 拆出修饰键与主键
        modifiers = 0
        main_key = ""
        for k in seq:
            low = k.lower()
            if low in _MODIFIER_BITS:
                modifiers |= _MODIFIER_BITS[low]
            else:
                main_key = low
        if not main_key:
            return self._err(tool_name, "invalid_params", "keys 中缺少非修饰的主键（如 \"a\"/\"enter\"）")
        self._dispatch_key(conn, main_key, modifiers)
        time.sleep(0.15)
        url_now, title_now = self._page_brief(conn)
        return self._result(tool_name, self._action_brief(
            f"已发送按键 {seq}", url_now, title_now) + self._dialog_notice(conn))


    def _dispatch_key(self, conn: CDPConnection, key: str, modifiers: int) -> None:
        """发送一次按键（keyDown + keyUp）。"""
        k = key.strip()
        if k.lower() in _KEY_MAP:
            kk, code, vk = _KEY_MAP[k.lower()]
        elif len(k) == 1:
            kk = k
            code = "Key" + k.upper() if k.isalpha() else "Digit" + k
            vk = ord(k.upper())
        else:
            kk, code, vk = k, k, 0

        base = {"key": kk, "code": code, "windowsVirtualKeyCode": vk,
                "nativeVirtualKeyCode": vk, "modifiers": modifiers}
        if len(kk) == 1 and vk and modifiers in (0, 8):
            down = dict(base)
            down["type"] = "keyDown"
            down["text"] = kk
            conn.call("Input.dispatchKeyEvent", down)
        else:
            down = dict(base)
            down["type"] = "rawKeyDown"
            conn.call("Input.dispatchKeyEvent", down)
        up = dict(base)
        up["type"] = "keyUp"
        conn.call("Input.dispatchKeyEvent", up)


    @staticmethod
    def _modifiers_bit(raw: Any) -> int:
        if not raw:
            return 0
        out = 0
        if isinstance(raw, str):
            raw = [raw]
        try:
            for m in raw:
                out |= _MODIFIER_BITS.get(str(m).lower(), 0)
        except Exception:
            pass
        return out


    def _tool_select(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        self._drain_dialogs(conn)
        entry, err = self._resolve_ref(params.get("ref"))
        if err:
            return self._err(tool_name, err, self._ref_err_text(err, params.get("ref")))
        values = params.get("values") or []
        if isinstance(values, str):
            values = [values]

        js_fn = r"""
function(values){
  var el = this;
  if (!el || String(el.tagName).toLowerCase() !== 'select') return 'not_select';
  var wanted = (values || []).map(function(v){ return String(v).toLowerCase(); });
  var changed = 0;
  for (var i = 0; i < el.options.length; i++) {
    var opt = el.options[i];
    var val = String(opt.value || '').toLowerCase();
    var txt = String(opt.textContent || '').trim().toLowerCase();
    var hit = wanted.indexOf(val) >= 0 || wanted.indexOf(txt) >= 0;
    if (hit && !opt.selected) { opt.selected = true; changed++; }
  }
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  return 'ok:' + changed;
}
"""
        if entry.backend_node_id is not None:
            obj = conn.call("DOM.resolveNode", {"backendNodeId": entry.backend_node_id}) or {}
            oid = (obj.get("object") or {}).get("objectId")
            if not oid:
                return self._err(tool_name, "select_failed", "无法解析该元素")
            raw = conn.call("Runtime.callFunctionOn", {
                "objectId": oid,
                "functionDeclaration": js_fn,
                "arguments": [{"value": values}],
                "returnByValue": True,
            })
            res_val = (raw or {}).get("result", {}).get("value")
        elif entry.by_selector:
            return self._err(tool_name, "select_failed",
                             "DOM 兜底路径暂不支持 select（请重新快照并优先使用 AX 节点）")
        else:
            return self._err(tool_name, "select_failed", "元素不可操作")

        if res_val == "not_select":
            return self._err(tool_name, "select_failed", "目标元素不是 <select> 下拉框")
        if res_val is None:
            return self._err(tool_name, "select_failed", "选择未生效")
        url_now, title_now = self._page_brief(conn)
        return self._result(tool_name, self._action_brief(
            f"已在 {entry.ref} 上选择 values={values}（结果 {res_val}）",
            url_now, title_now) + self._dialog_notice(conn))


    def _tool_scroll(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        direction = str(params.get("direction", "down") or "down").lower()
        amount = int(params.get("amount", 600) or 600)
        dy = amount if direction == "down" else -amount
        conn.call("Runtime.evaluate", {
            "expression": f"window.scrollBy(0, {int(dy)});",
            "returnByValue": True,
        })
        time.sleep(0.15)
        url_now, title_now = self._page_brief(conn)
        pos = conn.call("Runtime.evaluate", {
            "expression": "JSON.stringify({y: window.scrollY, h: document.body ? document.body.scrollHeight : 0})",
            "returnByValue": True,
        })
        pos_val = (pos or {}).get("result", {}).get("value") or ""
        return self._result(tool_name, self._action_brief(
            f"已滚动 {direction} {amount}px（当前 {pos_val}）", url_now, title_now))


    def _tool_get_text(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        self._drain_dialogs(conn)
        entry, err = self._resolve_ref(params.get("ref"))
        if err:
            return self._err(tool_name, err, self._ref_err_text(err, params.get("ref")))
        text = ""
        if entry.backend_node_id is not None:
            obj = conn.call("DOM.resolveNode", {"backendNodeId": entry.backend_node_id}) or {}
            oid = (obj.get("object") or {}).get("objectId")
            if oid:
                raw = conn.call("Runtime.callFunctionOn", {
                    "objectId": oid,
                    "functionDeclaration": "function(){ return this.innerText || this.textContent || ''; }",
                    "returnByValue": True,
                })
                text = str((raw or {}).get("result", {}).get("value") or "")
        elif entry.by_selector:
            js = ("(function(){var el=document.querySelector(%s);"
                  " return el ? (el.innerText || el.textContent || '') : '';})()"
                  % json.dumps(entry.by_selector))
            raw = conn.call("Runtime.evaluate", {"expression": js, "returnByValue": True})
            text = str((raw or {}).get("result", {}).get("value") or "")
        if entry.is_password:
            return self._result(tool_name, "该元素是密码框，不读取其内容。")
        text = text.strip()
        if len(text) > 4000:
            text = text[:4000] + "\n... (已截断)"
        return self._result(tool_name,
                            f"{entry.ref} (role={entry.role}) 的文本：\n{text or '(空)'}")


    # ---------------- 截图 ----------------
    def _tool_screenshot(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        self._drain_dialogs(conn)
        full = bool(params.get("full_page", False))
        capture: Dict[str, Any] = {"format": "jpeg", "quality": 70}
        if full:
            metrics = conn.call("Page.getLayoutMetrics") or {}
            css = metrics.get("cssContentSize") or metrics.get("contentSize") or {}
            w = int(css.get("width", 0) or 0)
            h = int(css.get("height", 0) or 0)
            if w > 0 and h > 0:
                capture["clip"] = {"x": 0, "y": 0, "width": w, "height": h, "scale": 1}
                capture["captureBeyondViewport"] = True
        raw = conn.call("Page.captureScreenshot", capture) or {}
        b64 = raw.get("data") or ""
        if not b64:
            return self._err(tool_name, "screenshot_failed", "未能获取截图数据")
        data_url = f"data:image/jpeg;base64,{b64}"
        url_now, title_now = self._page_brief(conn)
        header = (f"[{tool_name}] 工具执行结果：\n"
                  f"截图已附加（full_page={'true' if full else 'false'}）"
                  + self._action_brief("", url_now, title_now))
        content = [content_mod.text_part(header),
                   content_mod.image_part(data_url)]
        return {"role": "user", "content": content}


    # ---------------- 高级 ----------------
    def _tool_eval(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        allowed, code, reason = self._authz.check_eval()
        if not allowed:
            return self._err(tool_name, code, reason)
        conn, target = self._active_conn(params)
        expr = str(params.get("expression", ""))
        raw = conn.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": True,
        })
        val = (raw or {}).get("result", {}).get("value")
        if val is None:
            val = (raw or {}).get("result", {}).get("description") or ""
        text = str(val)
        if len(text) > 2000:
            text = text[:2000] + "\n... (已截断到 2000 字符)"
        return self._result(tool_name, text)


    def _tool_set_files(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        conn, target = self._active_conn(params)
        self._drain_dialogs(conn)
        entry, err = self._resolve_ref(params.get("ref"))
        if err:
            return self._err(tool_name, err, self._ref_err_text(err, params.get("ref")))
        paths = params.get("paths") or []
        if isinstance(paths, str):
            paths = [paths]
        abs_paths = []
        for p in paths:
            ap = os.path.abspath(str(p))
            if not os.path.exists(ap):
                return self._err(tool_name, "file_not_found", f"文件不存在: {ap}")
            abs_paths.append(ap)
        if entry.backend_node_id is None:
            return self._err(tool_name, "set_files_failed", "该元素不支持文件设置（需 AX 节点）")
        conn.call("DOM.setFileInputFiles", {
            "files": abs_paths,
            "backendNodeId": entry.backend_node_id,
        })
        url_now, title_now = self._page_brief(conn)
        return self._result(tool_name, self._action_brief(
            f"已为 {entry.ref} 设置文件：{abs_paths}", url_now, title_now))


    def _tool_downloads(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        dl_dir = self._download_dir()
        act = str(params.get("action", "list") or "list").lower()
        if act == "list":
            files = self._list_downloads(dl_dir)
            if not files:
                return self._result(tool_name, f"下载目录 {dl_dir} 中暂无文件。")
            lines = [f"下载目录 {dl_dir}（{len(files)} 个文件）："]
            for f in files[:50]:
                lines.append(f"- {f.name}  {f.stat().st_size} bytes")
            return self._result(tool_name, "\n".join(lines))
        # wait
        timeout_ms = int(params.get("timeout_ms", 5000) or 5000)
        before = {f.name for f in self._list_downloads(dl_dir)}
        deadline = time.time() + max(0.1, timeout_ms / 1000.0)
        while time.time() < deadline:
            now = {f.name for f in self._list_downloads(dl_dir)}
            new = now - before
            if new:
                return self._result(tool_name,
                                    f"检测到新下载文件：{', '.join(sorted(new))}")
            time.sleep(0.4)
        return self._result(tool_name,
                            f"等待超时（{timeout_ms}ms）：{dl_dir} 中没有新的下载文件。"
                            "若页面弹出了系统级保存对话框，请用 Computer Use 处理。")


    def _download_dir(self) -> Path:
        d = self._resolve_path(getattr(self.cfg, "download_dir", "") or "",
                               "browser_use/downloads")
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return d


    @staticmethod
    def _list_downloads(d: Path) -> List[Path]:
        try:
            return sorted([p for p in d.iterdir() if p.is_file()],
                          key=lambda p: p.stat().st_mtime)
        except Exception:
            return []


    def _ensure_download_behavior(self, conn: CDPConnection) -> None:
        """把下载重定向到 download_dir（设计稿开放决策 7，按已开启实现）。"""
        if self._download_behavior_set:
            return
        self._download_behavior_set = True
        try:
            conn.call("Browser.setDownloadBehavior", {
                "behavior": "allow",
                "downloadPath": str(self._download_dir()),
                "eventsEnabled": True,
            })
        except Exception:
            try:
                conn.call("Page.setDownloadBehavior", {
                    "behavior": "allow",
                    "downloadPath": str(self._download_dir()),
                })
            except Exception:
                pass


    # ---------------- ref 解析 ----------------
    def _resolve_ref(self, ref: Any) -> Tuple[Optional[snapshot_mod.RefEntry], str]:
        entry, err = self._assembler.ref_table.resolve(str(ref or ""))
        if err:
            return None, err
        return entry, ""


    def _ref_err_text(self, code: str, ref: Any) -> str:
        r = str(ref or "")
        if code == "ref_namespace":
            return (f"ref {r} 不属于本提供者（Browser Use 的 ref 以 b 开头；"
                    "CU 的 ref 以 e 开头，不要混用）")
        if code == "stale_ref":
            return f"ref {r} 已过期或不存在，必须先重新 browser_snapshot 再引用"
        return f"ref {r} 无效"


    # ---------------- 页面摘要 ----------------
    def _page_brief(self, conn: CDPConnection) -> Tuple[str, str]:
        """取当前页面的 url 与 title（失败返回空串）。"""
        js = ("(function(){ try { return JSON.stringify({u: location.href, t: document.title}); }"
              " catch(e) { return JSON.stringify({u:'', t:''}); } })()")
        try:
            raw = conn.call("Runtime.evaluate", {"expression": js, "returnByValue": True},
                            timeout=5.0)
            val = (raw or {}).get("result", {}).get("value")
            if val:
                d = json.loads(val)
                return str(d.get("u", "")), str(d.get("t", ""))
        except Exception:
            pass
        return "", ""


    @staticmethod
    def _action_brief(prefix: str, url: str, title: str) -> str:
        parts = [prefix] if prefix else []
        bits = []
        if url:
            bits.append(f"url={url}")
        if title:
            bits.append(f"title={title}")
        if bits:
            parts.append(" | ".join(bits))
        return " ｜ ".join(parts)


    def _dialog_notice(self, conn: CDPConnection) -> str:
        """处理并回报 JS 对话框（自动接受）。"""
        try:
            dialogs = self._engine.drain_dialogs()
        except Exception:
            dialogs = []
        if not dialogs:
            return ""
        lines = []
        for ev in dialogs[:3]:
            params = ev.get("params") or {}
            dtype = params.get("type", "alert")
            message = str(params.get("message", ""))[:120]
            try:
                conn.call("Page.handleJavaScriptDialog", {"accept": True})
            except Exception:
                pass
            lines.append(f"检测到 JS 对话框（{dtype}）：{message} —— 已自动接受")
        return "\n" + "\n".join(lines)


    def _drain_dialogs(self, conn: CDPConnection) -> None:
        """动作前清掉历史 dialog 事件（已处理过的）。"""
        try:
            dialogs = self._engine.drain_dialogs()
        except Exception:
            dialogs = []
        if not dialogs:
            return
        notice = self._dialog_notice_from_list(conn, dialogs)
        self._last_dialog_notice = (self._last_dialog_notice + "\n" + notice).strip()


    def _dialog_notice_from_list(self, conn: CDPConnection, dialogs: List[Dict[str, Any]]) -> str:
        lines = []
        for ev in dialogs[:3]:
            params = ev.get("params") or {}
            dtype = params.get("type", "alert")
            message = str(params.get("message", ""))[:120]
            try:
                conn.call("Page.handleJavaScriptDialog", {"accept": True})
            except Exception:
                pass
            lines.append(f"检测到 JS 对话框（{dtype}）：{message} —— 已自动接受")
        return "\n".join(lines)


    # ---------------- 结果包装 ----------------
    @staticmethod
    def _result(tool_name: str, text: str) -> Dict[str, Any]:
        return {
            "role": "system",
            "content": f"[{tool_name}] 工具执行结果：{text}",
        }


    @staticmethod
    def _err(tool_name: str, code: str, message: str) -> Dict[str, Any]:
        return {
            "role": "system",
            "content": f"[{tool_name}] [ERROR:{code}] {message}",
        }


    # ---------------- 会话生命周期 ----------------
    def reset_step_budget(self) -> None:
        """新 Query 开始：重置步数与频次计数（ref 表保留）。"""
        try:
            self._limiter.reset()
        except Exception:
            pass


    def end_session(self) -> None:
        """会话结束：清 ref 表、断连、关闭本进程 launch 的浏览器（attach 的不动）。"""
        try:
            if self._engine is not None:
                self._engine.shutdown(force=False)
        except Exception:
            pass
        self._assembler = SnapshotAssembler()
        self._active_target_id = ""
        self._enabled_domains.clear()
        self._download_behavior_set = False
        try:
            self._limiter.reset()
        except Exception:
            pass
