"""Computer Use CLI 层（设计稿第七章第 8 节）。

职责（全部在 CLI 层，引擎不 import CLI）：
- `/computer` 命令：状态查看、能力等级、授权管理（查看/撤销）、审计查看
- 授权确认渲染：把 approval 的询问回调接到终端输入（同步等待）
- 审计查看：读取 audit.jsonl 最近记录

用法：
    /computer                 显示当前状态
    /computer status          同上
    /computer audit [N]       查看最近 N 条审计记录（默认 20）
    /computer grants          查看已授权应用
    /computer revoke <exe>    撤销某应用授权
    /computer allow-input     授权「允许请求系统鼠标键盘」（会话级）
    /computer level L0|L1|L2  收紧能力等级（不能超过配置上限）
    /computer on|off          查询/提示功能开关状态（开关需改配置）
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from wdclaude.computer_use.approval import LEVEL_L0, LEVEL_L1, LEVEL_L2

_USAGE = """用法：
  /computer                      查看当前状态
  /computer status               同上
  /computer audit [N]            查看最近 N 条审计记录（默认 20）
  /computer grants               查看已授权应用
  /computer revoke <exe>         撤销某应用授权
  /computer allow-input          授权「允许请求系统鼠标键盘」（会话级）
  /computer level L0|L1|L2       收紧能力等级（不能超过配置上限）
"""


def _get_provider():
    """从工具注册表取 CU 提供者（未注册返回 None）。"""
    try:
        from wdclaude.llm_tool.registry import tool_registry
        return tool_registry.get_provider_of("cua_observe")
    except Exception:
        return None


def _get_cfg():
    try:
        from wdclaude.utility.config_loader import global_cfg
        return getattr(global_cfg, "computer_use", None)
    except Exception:
        return None


def register_ask_callback() -> bool:
    """把 approval 的询问回调接到终端输入（CLI 启动时调用）。

    Returns:
        bool: 是否成功注册（CU 未注册时 False）
    """
    provider = _get_provider()
    if provider is None:
        return False
    try:
        provider._ensure_init()
        mgr = getattr(provider, "_approval", None)
        if mgr is None:
            return False
        from wdclaude.cli import cli_print

        def _ask(prompt: str, choices: Optional[List[str]]) -> str:
            return cli_print.print_ask_user_question(prompt, choices) or ""

        mgr.set_ask_callback(_ask)
        return True
    except Exception:
        return False


def render_approval_prompt(prompt: str, choices: Optional[List[str]]) -> str:
    """授权确认渲染（供非终端场景直接调用，走 cli_print）。"""
    from wdclaude.cli import cli_print
    return cli_print.print_ask_user_question(prompt, choices) or ""


def handle_computer_command(argument: str = "") -> Dict[str, Any]:
    """处理 `/computer` 斜杠命令。

    Returns:
        dict: {"ok": bool, "message": str, "display": list[str]}
    """
    args = (argument or "").strip()
    parts = args.split()
    sub = parts[0].lower() if parts else "status"

    if sub in ("help", "-h", "--help"):
        return {"ok": True, "message": _USAGE, "display": _USAGE.splitlines()}

    if sub in ("on", "off"):
        cfg = _get_cfg()
        enabled = bool(getattr(cfg, "enabled", False)) if cfg is not None else False
        text = (
            f"Computer Use 当前为 {'开启' if enabled else '关闭'}。\n"
            f"开关由配置文件 computer_use.enabled 决定，修改后需重启会话生效。"
        )
        return {"ok": True, "message": text, "display": text.splitlines()}

    provider = _get_provider()
    if provider is None:
        text = (
            "Computer Use 未启用（computer_use.enabled=false 或平台不支持）。\n"
            "如需使用，请在 B/.wdclaude/config/config.yaml 中设置 computer_use.enabled: true 后重启。"
        )
        return {"ok": False, "message": text, "display": text.splitlines()}

    provider._ensure_init()
    if getattr(provider, "_unavailable_reason", ""):
        text = f"Computer Use 不可用：{provider._unavailable_reason}"
        return {"ok": False, "message": text, "display": text.splitlines()}

    mgr = provider._approval

    if sub in ("status", ""):
        text = provider._auth_status_text()
        return {"ok": True, "message": text, "display": text.splitlines()}

    if sub == "grants":
        grants = mgr.grants.list_grants()
        if not grants:
            return {"ok": True, "message": "当前没有授权记录。", "display": ["当前没有授权记录。"]}
        lines = ["已授权应用："]
        for g in grants:
            lines.append(f"  - {g.get('exe')} [{g.get('scope')}] {g.get('categories')}")
        text = "\n".join(lines)
        return {"ok": True, "message": text, "display": lines}

    if sub == "revoke":
        if len(parts) < 2:
            text = "用法：/computer revoke <exe 路径关键词>"
            return {"ok": False, "message": text, "display": [text]}
        keyword = " ".join(parts[1:]).lower()
        revoked = []
        for g in mgr.grants.list_grants():
            exe = str(g.get("exe") or "")
            if keyword in exe.lower() and mgr.grants.revoke(exe):
                revoked.append(exe)
        if revoked:
            text = "已撤销授权：\n" + "\n".join(f"  - {e}" for e in revoked)
            return {"ok": True, "message": text, "display": text.splitlines()}
        text = f"未找到匹配 {keyword} 的授权记录。"
        return {"ok": False, "message": text, "display": [text]}

    if sub == "allow-input":
        mgr.grant_system_input()
        text = "已授权「允许请求系统鼠标键盘」（会话级，新会话需重新授权）。"
        return {"ok": True, "message": text, "display": [text]}

    if sub == "level":
        if len(parts) < 2:
            text = f"当前能力等级：{mgr.effective_level()}（可选 L0/L1/L2，不能超过配置上限）"
            return {"ok": True, "message": text, "display": [text]}
        want = parts[1].upper()
        if want not in (LEVEL_L0, LEVEL_L1, LEVEL_L2):
            text = "等级取值非法，可选 L0 / L1 / L2。"
            return {"ok": False, "message": text, "display": [text]}
        actual = mgr.set_level(want)
        text = f"能力等级已设为 {actual}（配置上限：{mgr.max_level}）。"
        return {"ok": True, "message": text, "display": [text]}

    if sub == "audit":
        limit = 20
        if len(parts) >= 2:
            try:
                limit = max(1, int(parts[1]))
            except (TypeError, ValueError):
                limit = 20
        records = mgr.audit.read_recent(limit)
        if not records:
            text = "暂无审计记录。"
            return {"ok": True, "message": text, "display": [text]}
        lines = [f"最近 {len(records)} 条审计记录："]
        for r in records:
            lines.append(
                f"  [{r.get('ts')}] {r.get('action')} | {r.get('target')} | "
                f"{r.get('result')} {r.get('error_code') or ''}"
            )
        text = "\n".join(lines)
        return {"ok": True, "message": text, "display": lines}

    text = f"未知子命令：{sub}\n{_USAGE}"
    return {"ok": False, "message": text, "display": text.splitlines()}


def is_slash_command(user_input: str) -> bool:
    """用户输入是否为 /computer 命令。"""
    text = (user_input or "").strip()
    return text == "/computer" or text.startswith("/computer ")


def dispatch_if_command(user_input: str) -> Optional[Dict[str, Any]]:
    """如果是 /computer 命令则处理并返回结果，否则返回 None。"""
    if not is_slash_command(user_input):
        return None
    argument = user_input.strip()[len("/computer"):].strip()
    return handle_computer_command(argument)
