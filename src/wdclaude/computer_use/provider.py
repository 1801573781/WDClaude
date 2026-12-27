"""工具提供者（Computer Use，设计稿第四章 + 第七章）。

职责：
- 工具描述清单与提示词拼装（含操作纪律文本块）
- 参数校验
- 执行调度：转成 L2 IPC 调用，组装观察结果（树摘要 + 截图）
- 授权状态机调用（approval.py）、限流断路（ActionLimiter）
- 上下文预算裁剪（observe.py）

约束：
- 不 import CLI（授权确认通过 approval.ask_callback 注入）
- 返回 dict（role/content），与 execute_code_tool 同构
- 只有 computer_use.enabled=true 时才注册（registry.bootstrap_providers）
- 本模块任何失败都不得影响 WDClaude 其余功能
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from wdclaude.computer_use import observe as observe_mod
from wdclaude.computer_use.approval import (
    ActionLimiter,
    ApprovalManager,
    LEVEL_L0,
    LEVEL_L1,
    LEVEL_L2,
    classify_action_category,
    is_destructive,
    is_password_node,
)
from wdclaude.computer_use.transport import HelperClient, HelperConfig, HelperError
from wdclaude.message import content as content_mod

# ------------------------------------------------------------------
# 工具清单（描述与参数 schema）
# ------------------------------------------------------------------
TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "name": "cua_list_windows",
        "group": "observe",
        "description": "列出顶层窗口（标题/进程/类名/矩形/是否高权限）",
        "params": {"include_hidden": "bool(可选，默认 false)"},
    },
    {
        "name": "cua_observe",
        "group": "observe",
        "description": "观察目标窗口：UIA 树摘要 + 截图（返回 ref 表，用于后续动作）",
        "params": {"window_id": "int", "include_tree": "bool(默认 true)",
                   "include_screenshot": "bool(默认 true)"},
    },
    {
        "name": "cua_query_elements",
        "group": "observe",
        "description": "按角色或名称模式筛选节点（定向下一层，避免一次全树）",
        "params": {"window_id": "int", "role": "str(可选)",
                   "name_pattern": "str(可选)", "limit": "int(默认 20)"},
    },
    {
        "name": "cua_wait_for",
        "group": "observe",
        "description": "等待条件成立（exists 元素出现 / pixel_stable 像素稳定）",
        "params": {"window_id": "int", "condition": "object",
                   "timeout_ms": "int(默认 3000)"},
    },
    {
        "name": "cua_invoke",
        "group": "mode",
        "description": "对 ref 元素调用 InvokePattern（不依赖焦点与坐标，最稳定）",
        "params": {"window_id": "int", "ref": "str"},
    },
    {
        "name": "cua_set_value",
        "group": "mode",
        "description": "对 ref 元素调用 ValuePattern 写入文本（密码框一律拒绝）",
        "params": {"window_id": "int", "ref": "str", "value": "str"},
    },
    {
        "name": "cua_toggle",
        "group": "mode",
        "description": "对 ref 元素调用 TogglePattern",
        "params": {"window_id": "int", "ref": "str"},
    },
    {
        "name": "cua_select",
        "group": "mode",
        "description": "对 ref 元素调用 SelectionItemPattern",
        "params": {"window_id": "int", "ref": "str"},
    },
    {
        "name": "cua_scroll",
        "group": "mode",
        "description": "对 ref 元素调用 ScrollPattern 滚动",
        "params": {"window_id": "int", "ref": "str", "direction": "str",
                   "amount": "int(默认 1)"},
    },
    {
        "name": "cua_click",
        "group": "input",
        "description": "坐标点击（需前台 + 遮挡校验 + 系统鼠标键盘授权）",
        "params": {"window_id": "int", "x": "int", "y": "int",
                   "double": "bool(可选)"},
    },
    {
        "name": "cua_type_text",
        "group": "input",
        "description": "输入文本（SendInput Unicode）",
        "params": {"window_id": "int", "text": "str"},
    },
    {
        "name": "cua_key",
        "group": "input",
        "description": "按键组合（如 enter / ctrl+s）",
        "params": {"window_id": "int", "keys": "list[str]"},
    },
    {
        "name": "cua_activate",
        "group": "window",
        "description": "激活/置目标窗口到前台",
        "params": {"window_id": "int"},
    },
    {
        "name": "cua_move_resize",
        "group": "window",
        "description": "移动/缩放窗口（物理像素）",
        "params": {"window_id": "int", "x": "int", "y": "int",
                   "width": "int", "height": "int"},
    },
    {
        "name": "cua_launch_app",
        "group": "window",
        "description": "按可执行路径启动应用",
        "params": {"exe": "str", "args": "list[str](可选)"},
    },
    {
        "name": "cua_summary",
        "group": "aux",
        "description": "返回当前观察摘要（不重新截图，省一次往返）",
        "params": {},
    },
    {
        "name": "cua_auth_status",
        "group": "aux",
        "description": "列出当前授权状态（能力等级 / 已授权应用 / 拒绝清单）",
        "params": {},
    },
]

# 操作纪律文本块（与工具描述一起注入，不写进主系统提示词）
DISCIPLINE_TEXT = """Computer Use 操作纪律（务必遵守）：
1. 先观察后动作：任何动作前先 cua_observe 拿 ref；不要凭上一轮的 ref 直接动作。
2. 优先用模式类工具（cua_invoke/cua_set_value/cua_toggle/cua_select/cua_scroll）；
   坐标点击只是最后手段。
3. ref 失效就重新观察：收到 stale_ref / element_gone 时立即 cua_observe，不要猜。
4. 窗口或弹窗变化先重新观察：出现弹窗/窗口标题变化时先 cua_list_windows 或 cua_observe。
5. 每次只做一个语义动作，做完等结果确认界面变化再决定下一步。
6. 遇到不安全提示（密码框/高权限窗口/拒绝清单/锁屏）就停下报告，不要尝试绕过。
7. 不要连续尝试同一失败动作；连续两次失败就重新观察或报告卡住。
"""

# 工具名 -> 请求方法 映射
_TOOL_TO_METHOD: Dict[str, str] = {
    "cua_list_windows": "list_windows",
    "cua_observe": "observe",
    "cua_query_elements": "query_elements",
    "cua_wait_for": "wait_for",
    "cua_invoke": "mode_action",
    "cua_set_value": "mode_action",
    "cua_toggle": "mode_action",
    "cua_select": "mode_action",
    "cua_scroll": "mode_action",
    "cua_click": "input_action",
    "cua_type_text": "input_action",
    "cua_key": "input_action",
    "cua_activate": "window_action",
    "cua_move_resize": "window_action",
    "cua_launch_app": "launch_app",
    "cua_summary": "summary",
    "cua_auth_status": "auth_status",
}


class ComputerUseProvider:
    """Computer Use 工具提供者（实现 registry.ToolProvider 接口）。"""

    name = "computer_use"


    def __init__(self, cu_cfg: Any = None):
        self.cfg = cu_cfg
        self.enabled = bool(getattr(cu_cfg, "enabled", False)) if cu_cfg is not None else False
        # L2 客户端（懒启动，首次调用才启动辅助进程）
        self._client: Optional[HelperClient] = None
        # 观测组装器（含 ref 表、增量对比、截图预算）
        self._assembler = observe_mod.ObservationAssembler()
        # 授权与限流
        self._approval: Optional[ApprovalManager] = None
        self._limiter = ActionLimiter(
            max_steps=int(getattr(cu_cfg, "max_steps", 60) or 60),
            max_actions_per_minute=int(getattr(cu_cfg, "max_actions_per_minute", 120) or 120),
        )
        self._last_window: Optional[Dict[str, Any]] = None
        self._last_summary: str = ""
        self._unavailable_reason: str = ""
        self._initialized = False

    # ---------------- 初始化 ----------------
    def _ensure_init(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        try:
            self._init_approval()
            self._init_client()
        except Exception as e:
            self._unavailable_reason = f"Computer Use 初始化失败: {e}"


    def _init_approval(self) -> None:
        cfg = self.cfg
        grants_file = self._resolve_path(getattr(cfg, "grants_file", ""),
                                         "computer_use/grants.json")
        audit_path = self._resolve_path(getattr(cfg, "audit_log", ""),
                                        "log/computer_use/audit.jsonl")
        deny_list = getattr(cfg, "deny_list", None)
        self._approval = ApprovalManager(
            max_level=str(getattr(cfg, "max_level", LEVEL_L1) or LEVEL_L1),
            grants_file=grants_file,
            deny_list=list(deny_list) if deny_list else None,
            auto_confirm_destructive=bool(
                getattr(cfg, "auto_confirm_destructive", False)),
            audit_log_path=audit_path,
            audit_screenshots=bool(getattr(cfg, "audit_screenshots", False)),
        )


    def _init_client(self) -> None:
        cfg = self.cfg
        helper_cfg = HelperConfig(
            helper_path=str(getattr(cfg, "helper_path", "") or ""),
            helper_args=list(getattr(cfg, "helper_args", []) or []),
            python_executable=str(getattr(cfg, "python_executable", "") or ""),
            request_timeout=float(getattr(cfg, "request_timeout", 20.0) or 20.0),
            handshake_timeout=float(getattr(cfg, "handshake_timeout", 30.0) or 30.0),
            auto_restart=bool(getattr(cfg, "auto_restart", True)),
        )
        # 替身后端（stub）可选：配置 helper_mode=stub 时用替身（无桌面测试）
        stub = None
        if str(getattr(cfg, "helper_mode", "") or "").lower() == "stub":
            try:
                from wdclaude.computer_use.helper.stub_helper import StubHelper
                stub = StubHelper()
            except Exception:
                stub = None
        self._client = HelperClient(helper_cfg, in_process_helper=stub)


    @staticmethod
    def _resolve_path(raw: str, default_relative: str) -> Path:
        """把配置里的相对路径锚定到 B/.wdclaude 下。"""
        try:
            from wdclaude.paths import paths as _paths
            base = _paths.data_root
        except Exception:
            base = Path.cwd() / ".wdclaude"
        if raw:
            p = Path(raw)
            return p if p.is_absolute() else Path(base) / p
        return Path(base) / default_relative


    # ---------------- registry 接口 ----------------
    def describe_tools(self) -> List[Dict[str, Any]]:
        return [dict(t) for t in TOOL_SPECS]


    def available(self) -> bool:
        if not self.enabled:
            return False
        self._ensure_init()
        if self._unavailable_reason:
            return False
        return True


    def format_prompt_section(self) -> str:
        """提示词拼装段：工具清单 + 纪律文本（关闭时由 registry 返回空串）。"""
        lines = ["# Computer Use 工具（操作 Windows 桌面）",
                 "通过通用逃逸标签调用，标签体为 JSON 参数：",
                 '<tool name="cua_observe">{"window_id": 1024}</tool>',
                 ""]
        lt = chr(60)
        gt = chr(62)
        for spec in TOOL_SPECS:
            params = spec.get("params") or {}
            param_desc = ", ".join(f"{k}: {v}" for k, v in params.items()) or "无参数"
            lines.append(f"- {spec['name']}: {spec['description']}")
            lines.append(f"    参数: {param_desc}")
        lines.append("")
        lines.append("调用前必须确认参数写全（空 JSON 会被参数校验直接拒绝）：")
        lines.append(lt + 'tool name="cua_type_text">' + '{"window_id": 1024, "text": "hello"}' + lt + "/tool" + gt)
        lines.append(lt + 'tool name="cua_key">' + '{"window_id": 1024, "keys": ["ctrl", "s"]}' + lt + "/tool" + gt)
        lines.append("")
        lines.append(DISCIPLINE_TEXT)
        return "\n".join(lines)


    # ---------------- 执行入口 ----------------
    def execute(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """执行 CU 工具，返回 {"role": "system"|"user", "content": str|list}。"""
        self._ensure_init()
        if self._unavailable_reason:
            return self._err(tool_name, "helper_unavailable", self._unavailable_reason)

        method = _TOOL_TO_METHOD.get(tool_name)
        if method is None:
            return self._err(tool_name, "invalid_params", f"未知的 CU 工具: {tool_name}")

        # 辅助类工具（不消耗步数）
        if tool_name == "cua_summary":
            return self._result(tool_name, self._last_summary or "（尚未观察任何窗口）")
        if tool_name == "cua_auth_status":
            return self._result(tool_name, self._auth_status_text())

        # 限流（每个动作一步）
        blocked = self._limiter.begin_step()
        if blocked is not None:
            return self._err(tool_name, blocked.code, blocked.reason)

        try:
            return self._dispatch(tool_name, method, params or {})
        except HelperError as e:
            self._on_helper_error(e)
            return self._err(tool_name, e.code, e.message)
        except Exception as e:
            return self._err(tool_name, "internal_error", str(e))


    def _dispatch(self, tool_name: str, method: str,
                  params: Dict[str, Any]) -> Dict[str, Any]:
        # 1) 前置校验
        invalid = self._validate(tool_name, params)
        if invalid:
            return self._err(tool_name, "invalid_params", invalid)

        # 2) 授权判定（观察类直接放行；动作类需要 exe/标题）
        window = self._lookup_window(params) if method not in ("list_windows", "launch_app") else None
        target_meta = self._target_meta(method, params, window)
        decision = self._approval.check(
            method=method,
            exe=target_meta.get("exe", ""),
            title=target_meta.get("title", ""),
            elevated=bool(target_meta.get("elevated")),
            locked=bool(target_meta.get("locked")),
            secure_desktop=bool(target_meta.get("secure_desktop")),
            destructive=bool(target_meta.get("destructive")),
            is_password_target=bool(target_meta.get("is_password_target")),
            request_detail=self._describe_request(tool_name, params),
        )
        if not decision.allowed:
            self._audit(method, target_meta, "denied", decision.code, decision.reason)
            return self._err(tool_name, decision.code, decision.reason)

        # 3) 转换为 IPC 调用（cua_activate 失败时回退 restore，兼容最小化窗口
        #    ——SetForegroundWindow 对处于最小化状态的窗口会直接失败）
        rpc_params = self._to_rpc_params(tool_name, method, params, window)
        try:
            result = self._client_call(method, rpc_params)
        except HelperError as _first_err:
            if tool_name != "cua_activate":
                raise
            fallback = dict(rpc_params)
            fallback["action"] = "restore"
            result = self._client_call(method, fallback)
            if isinstance(result, dict):
                result.setdefault("note", "activate 失败，已改走 restore 还原窗口")

        # 4) 组装结果
        out = self._format_result(tool_name, method, params, result, window)
        self._audit(method, target_meta, "ok", "", "")
        return out


    # ---------------- 参数校验 ----------------
    @staticmethod
    def _validate(tool_name: str, params: Dict[str, Any]) -> str:
        def need_int(key: str) -> Optional[str]:
            v = params.get(key)
            if v is None:
                return f"缺少必填参数 {key}"
            try:
                int(v)
            except (TypeError, ValueError):
                return f"参数 {key} 必须是整数（收到 {v!r}）"
            return None

        if tool_name == "cua_observe":
            return need_int("window_id")
        if tool_name in ("cua_query_elements", "cua_wait_for", "cua_click",
                         "cua_type_text", "cua_key", "cua_activate"):
            err = need_int("window_id")
            return err or ""
        if tool_name in ("cua_invoke", "cua_toggle", "cua_select", "cua_scroll"):
            if not params.get("window_id") or not params.get("ref"):
                return "缺少必填参数 window_id 与 ref"
            return ""
        if tool_name == "cua_set_value":
            if not params.get("window_id") or not params.get("ref"):
                return "缺少必填参数 window_id 与 ref"
            if "value" not in params:
                return "缺少必填参数 value"
            return ""
        if tool_name == "cua_move_resize":
            for k in ("window_id", "x", "y", "width", "height"):
                if params.get(k) is None:
                    return f"缺少必填参数 {k}"
            return ""
        if tool_name == "cua_launch_app":
            if not params.get("exe"):
                return "缺少必填参数 exe"
            return ""
        if tool_name == "cua_click":
            for k in ("x", "y"):
                if params.get(k) is None:
                    return f"缺少必填参数 {k}"
            return ""
        return ""


    # ---------------- 目标窗口元信息 ----------------
    def _lookup_window(self, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """按 window_id 从最近观察/列表缓存拿窗口元信息（含 exe/elevated）。"""
        wid = params.get("window_id")
        if wid is None:
            return self._last_window
        try:
            wid_int = int(wid)
        except (TypeError, ValueError):
            return None
        if self._last_window and int(self._last_window.get("window_id", -1)) == wid_int:
            return self._last_window
        # 通过辅助进程补查一次窗口信息（轻量、受限流外的观察调用）
        try:
            res = self._client_call("list_windows", {"include_hidden": False})
            for w in (res or {}).get("windows") or []:
                if int(w.get("window_id", -1)) == wid_int:
                    return w
        except Exception:
            pass
        return None


    def _target_meta(self, method: str, params: Dict[str, Any],
                     window: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """组装授权判定所需的元信息（含安全探测与破坏性分类）。"""
        meta: Dict[str, Any] = {
            "exe": (window or {}).get("exe", ""),
            "title": (window or {}).get("title", ""),
            "elevated": bool((window or {}).get("elevated")),
            "locked": False,
            "secure_desktop": False,
            "destructive": False,
            "is_password_target": False,
        }
        # 密码框：ref 解析到的节点带 is_password
        ref = params.get("ref")
        if ref:
            node = self._assembler.ref_table.meta_of(str(ref))
            if node is not None:
                meta["is_password_target"] = is_password_node(node)
                if is_destructive(role=str(node.get("role", "")),
                                  name=str(node.get("name", ""))):
                    meta["destructive"] = True
        if method in ("mode_action", "input_action"):
            # 安全探测：锁屏 / 高权限（辅助进程侧查询，失败不阻断）
            try:
                probe = self._client_call(
                    "security_probe", {"window_id": params.get("window_id")})
                if isinstance(probe, dict):
                    meta["locked"] = bool(probe.get("locked"))
                    meta["secure_desktop"] = bool(probe.get("secure_desktop"))
                    meta["elevated"] = meta["elevated"] or bool(probe.get("elevated"))
            except Exception:
                pass
        return meta


    @staticmethod
    def _describe_request(tool_name: str, params: Dict[str, Any]) -> str:
        """人类可读的动作说明（授权对话框展示 + 审计）。"""
        summary = {
            k: v for k, v in params.items()
            if k != "text" and not str(k).startswith("_")
        }
        if "text" in params:
            summary["text"] = f"<{len(str(params.get('text')))} 字符>"
        try:
            return f"{tool_name} {json.dumps(summary, ensure_ascii=False)[:200]}"
        except Exception:
            return tool_name


    # ---------------- IPC 参数转换 ----------------
    def _to_rpc_params(self, tool_name: str, method: str, params: Dict[str, Any],
                       window: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if tool_name == "cua_list_windows":
            return {"include_hidden": bool(params.get("include_hidden", False))}
        if tool_name == "cua_observe":
            cfg = self.cfg
            return {
                "window_id": int(params["window_id"]),
                "include_tree": bool(params.get("include_tree", True)),
                "include_screenshot": bool(params.get("include_screenshot", True)),
                "tree_depth": int(getattr(cfg, "tree_max_depth", 6) or 6),
                "tree_nodes": int(getattr(cfg, "tree_max_nodes", 200) or 200),
                "value_max_chars": int(getattr(cfg, "value_max_chars", 80) or 80),
            }
        if tool_name == "cua_query_elements":
            return {
                "window_id": int(params["window_id"]),
                "role": str(params.get("role", "") or ""),
                "name_pattern": str(params.get("name_pattern", "") or ""),
                "limit": int(params.get("limit", 20) or 20),
            }
        if tool_name == "cua_wait_for":
            return {
                "window_id": int(params["window_id"]),
                "condition": params.get("condition") or {"kind": "pixel_stable"},
                "timeout_ms": int(params.get("timeout_ms", 3000) or 3000),
            }
        if method == "mode_action":
            action = {
                "cua_invoke": "invoke",
                "cua_set_value": "value",
                "cua_toggle": "toggle",
                "cua_select": "select",
                "cua_scroll": "scroll",
            }[tool_name]
            ref = str(params.get("ref", ""))
            # ref -> 辅助进程侧元素标识（runtime_id）
            resolved, err_code = self._assembler.ref_table.resolve(ref)
            if err_code:
                raise HelperError("stale_ref",
                                  f"ref {ref} 已过期或不存在，必须先重新观察（cua_observe）。")
            rpc: Dict[str, Any] = {
                "window_id": int(params["window_id"]),
                "ref": resolved or ref,
                "action": action,
            }
            if action == "value":
                rpc["value"] = str(params.get("value", ""))
            if action == "scroll":
                rpc["direction"] = str(params.get("direction", "down"))
                rpc["amount"] = int(params.get("amount", 1) or 1)
            return rpc
        if method == "input_action":
            action = {
                "cua_click": "double_click" if params.get("double") else "click",
                "cua_type_text": "type_text",
                "cua_key": "key",
            }[tool_name]
            rpc = {"window_id": int(params["window_id"]), "action": action}
            if tool_name == "cua_click":
                rpc["x"] = int(params.get("x", 0))
                rpc["y"] = int(params.get("y", 0))
            elif tool_name == "cua_type_text":
                rpc["text"] = str(params.get("text", ""))
            elif tool_name == "cua_key":
                keys = params.get("keys") or []
                rpc["keys"] = [str(k) for k in keys] if isinstance(keys, list) else [str(keys)]
            return rpc
        if method == "window_action":
            if tool_name == "cua_activate":
                return {"window_id": int(params["window_id"]), "action": "activate"}
            return {
                "window_id": int(params["window_id"]),
                "action": "move_resize",
                "x": int(params.get("x", 0)),
                "y": int(params.get("y", 0)),
                "width": int(params.get("width", 0)),
                "height": int(params.get("height", 0)),
            }
        if tool_name == "cua_launch_app":
            return {"exe": str(params.get("exe", "")),
                    "args": list(params.get("args") or [])}
        return dict(params)


    def _client_call(self, method: str, params: Dict[str, Any]) -> Any:
        """调用辅助进程（懒启动 + 握手）。"""
        if self._client is None:
            self._init_client()
        self._client.ensure_started()
        return self._client.call(method, params)


    def _on_helper_error(self, err: HelperError) -> None:
        """辅助进程崩溃/超时：清空会话状态（ref 表作废），让模型重新观察。"""
        if err.code in ("helper_crashed", "timeout"):
            self._assembler.reset()
            self._last_window = None
            self._last_summary = ""


    # ---------------- 结果格式化 ----------------
    def _format_result(self, tool_name: str, method: str, params: Dict[str, Any],
                       result: Any, window: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if tool_name == "cua_list_windows":
            return self._result(tool_name, self._format_windows(result))

        if tool_name == "cua_observe":
            return self._format_observe(tool_name, result)

        if tool_name == "cua_query_elements":
            nodes = (result or {}).get("nodes") or []
            return self._result(tool_name, self._format_nodes(nodes))

        if tool_name == "cua_wait_for":
            res = result or {}
            return self._result(tool_name,
                                f"等待结果: satisfied={res.get('satisfied')} "
                                f"elapsed={res.get('elapsed_ms')}ms")

        # 动作类：动作后稳定检测与结果
        res = result if isinstance(result, dict) else {}
        stability = res.get("stability") or "stable"
        effect = res.get("effect") or {}
        modal = res.get("modal_windows") or []
        parts = [f"动作 {tool_name} 已执行"]
        if effect:
            parts.append(f"效果: {json.dumps(effect, ensure_ascii=False)[:300]}")
        parts.append(f"界面: {stability}")
        if modal:
            parts.append(f"检测到 {len(modal)} 个弹窗/模态窗口，请先重新观察再继续")
        # 重复动作断路（观测哈希 + 动作签名相同）
        snap_hash = str(res.get("snapshot_hash") or "")
        sig = f"{tool_name}|{json.dumps(params, ensure_ascii=False, sort_keys=True)}"
        blocked = self._limiter.record_signature(snap_hash, sig)
        if blocked is not None:
            parts.append(f"[强制终止] {blocked.reason}")
        if stability == "unstable":
            parts.append("提示: 界面不稳定，可调用 cua_wait_for(pixel_stable) 或重试一次")
        return self._result(tool_name, "\n".join(parts))


    def _format_windows(self, result: Any) -> str:
        windows = (result or {}).get("windows") or []
        if not windows:
            return "未找到任何可见顶层窗口。"
        lines = [f"找到 {len(windows)} 个窗口："]
        for w in windows:
            lines.append(
                f"- window_id={w.get('window_id')} 标题「{str(w.get('title', ''))[:60]}」 "
                f"进程={w.get('process', '?')} 矩形={w.get('rect')} "
                f"exe={w.get('exe', '')} 高权限={w.get('elevated')} "
                f"前台={w.get('foreground')}"
            )
        return "\n".join(lines)


    def _format_observe(self, tool_name: str, result: Any) -> Dict[str, Any]:
        """观察结果：树摘要（文本）+ 截图（图像段，多模态 content 数组）。"""
        res = result if isinstance(result, dict) else {}
        window = res.get("window") or {}
        if window.get("window_id"):
            self._last_window = window

        assembled = self._assembler.assemble(
            window=window,
            tree=res.get("tree") or [],
            screenshot=res.get("screenshot"),
            modal_windows=res.get("modal_windows") or [],
            tree_degraded=bool(res.get("tree_degraded")),
        )
        self._last_summary = assembled["summary"]

        header = (f"[{tool_name}] 工具执行结果：\n"
                  f"ref 表已更新（共 {len(assembled.get('ref_map') or {})} 个 ref，"
                  f"仅本帧有效）。")
        text = header + "\n" + assembled["summary"]

        screenshot = assembled.get("screenshot")
        if screenshot and screenshot.get("data_url"):
            max_edge = int(getattr(self.cfg, "screenshot_max_long_edge", 1280) or 1280)
            data_url = observe_mod.downscale_data_url(screenshot["data_url"], max_edge)
            # 调试开关：截图落盘（默认关）
            if bool(getattr(self.cfg, "store_screenshots", False)):
                try:
                    from wdclaude.paths import paths as _paths
                    observe_mod.save_debug_screenshot(
                        data_url, _paths.data_root / "log" / "computer_use" / "screenshots",
                        name=f"frame_{int(time.time())}")
                except Exception:
                    pass
            # 多模态内容数组：文本段 + 图像段（仅 CU 观察结果产生数组形态）
            content = [
                content_mod.text_part(text),
                content_mod.image_part(data_url),
            ]
            return {"role": "user", "content": content}

        return self._result(tool_name, text)


    def _format_nodes(self, nodes: List[Dict[str, Any]]) -> str:
        if not nodes:
            return "未匹配到任何节点。"
        lines = [f"匹配到 {len(nodes)} 个节点："]
        for n in nodes[:50]:
            ref = self._assembler.ref_table.ref_of(observe_mod.node_id_of(n))
            lines.append(
                f"- ref={ref or '-'} 角色={n.get('role')} "
                f"名称「{str(n.get('name', ''))[:60]}」 "
                f"模式={n.get('patterns')} bounds={n.get('bounds')} "
                f"enabled={n.get('enabled')}"
            )
        return "\n".join(lines)


    def _auth_status_text(self) -> str:
        mgr = self._approval
        if mgr is None:
            return "授权管理器尚未初始化。"
        grants = mgr.grants.list_grants()
        lines = [
            f"当前能力等级: {mgr.effective_level()}（上限由配置 computer_use.max_level 决定）",
            f"系统鼠标键盘授权: {'已授权' if mgr.has_system_input() else '未授权'}",
            f"拒绝清单: {', '.join(mgr.deny_list()[:12]) or '（空）'}",
            f"授权记录: {len(grants)} 条",
        ]
        for g in grants[:20]:
            lines.append(f"  - {g.get('exe')} [{g.get('scope')}] {g.get('categories')}")
        return "\n".join(lines)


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


    def _audit(self, method: str, meta: Dict[str, Any], result: str,
               code: str = "", reason: str = "") -> None:
        mgr = self._approval
        if mgr is None:
            return
        mgr.audit.write(
            action=method,
            target=f"{meta.get('exe', '')} / {meta.get('title', '')}".strip(" /"),
            result=result,
            error_code=code,
            detail=reason,
        )


    # ---------------- 会话生命周期 ----------------
    def reset_step_budget(self) -> None:
        """新 Query 开始：重置单次任务的步数与频次计数（授权/ref 表保留）。"""
        try:
            self._limiter.reset()
        except Exception:
            pass


    def end_session(self) -> None:
        """会话结束：清理 session 授权、复位限流与观测状态、停止辅助进程。"""
        try:
            if self._approval is not None:
                self._approval.end_session()
        except Exception:
            pass
        self._limiter.reset()
        self._assembler.reset()
        self._last_window = None
        self._last_summary = ""
        try:
            if self._client is not None:
                self._client.stop()
        except Exception:
            pass
