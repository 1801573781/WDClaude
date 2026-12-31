"""Browser Use 授权与限流（设计稿第 7 章）。

三件事：
1. 域名策略：domain_allow_list / domain_deny_list（支持后缀匹配）。
2. 闸门：file:// 导航、browser_eval、下载动作受配置开关控制。
3. 限流：动作步数 + 每分钟动作数（与 CU 的 ActionLimiter 同构语义）。
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse


# 默认拒绝关键词（命中域名/URL 即拒绝），与 CU 的 deny_list 语义一致
DEFAULT_DENY_PATTERNS = ("chrome://settings/passwords",)


def host_of(url: str) -> str:
    """取 URL 的 host（无 host 时返回空串）。"""
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _match_suffix(host: str, pattern: str) -> bool:
    """host 是否命中 pattern（含后缀匹配：a.b.com 命中 b.com）。"""
    host = (host or "").lower()
    p = (pattern or "").lower().strip()
    if not p or not host:
        return False
    if host == p:
        return True
    return host.endswith("." + p)


class Authz:
    """域名与动作闸门判定。"""

    def __init__(self, cfg: Any = None, deny_list: Optional[List[str]] = None):
        self.allow_list = self._as_list(getattr(cfg, "domain_allow_list", None))
        self.deny_list = self._as_list(getattr(cfg, "domain_deny_list", None))
        self.deny_keywords = self._as_list(getattr(cfg, "deny_list", None)) or []
        if deny_list:
            self.deny_keywords = list(deny_list)
        self.allow_eval = bool(getattr(cfg, "allow_eval", False))
        self.allow_file_url = bool(getattr(cfg, "allow_file_url", False))


    @staticmethod
    def _as_list(v: Any) -> List[str]:
        if not v:
            return []
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        try:
            return [str(x).strip() for x in v if str(x).strip()]
        except Exception:
            return []


    def check_url(self, url: str) -> Tuple[bool, str, str]:
        """校验目标 URL。返回 (allowed, code, reason)。"""
        u = (url or "").strip()
        if not u:
            return False, "invalid_params", "URL 为空"

        scheme = ""
        try:
            scheme = (urlparse(u).scheme or "").lower()
        except Exception:
            scheme = ""

        # file:// 默认闸门关闭
        if scheme == "file" and not self.allow_file_url:
            return False, "file_url_blocked", \
                "导航到 file:// 被禁止（配置 browser_use.allow_file_url 可开启）"

        # 非 http(s)/file 的一律拒绝（chrome://、about: 归 CU）
        if scheme not in ("http", "https", "file"):
            return False, "scheme_blocked", \
                f"不支持的 URL 协议 {scheme or '(空)'}，chrome:// 等页面请改用 Computer Use"

        compact = u.replace(" ", "")
        for pat in DEFAULT_DENY_PATTERNS:
            if pat.replace(" ", "") in compact:
                return False, "denied", f"命中默认拒绝清单: {pat}"
        for kw in self.deny_keywords:
            if kw and kw.lower() in compact.lower():
                return False, "denied", f"命中拒绝清单关键词: {kw}"

        host = host_of(u)
        if self.allow_list:
            if not any(_match_suffix(host, a) for a in self.allow_list):
                return False, "domain_not_allowed", \
                    f"域名 {host or '(无)'} 不在 domain_allow_list 中"
        if self.deny_list:
            if any(_match_suffix(host, d) for d in self.deny_list):
                return False, "domain_denied", f"域名 {host or '(无)'} 命中 domain_deny_list"

        return True, "", ""


    def check_eval(self) -> Tuple[bool, str, str]:
        """browser_eval 闸门。"""
        if not self.allow_eval:
            return False, "eval_disabled", \
                "browser_eval 已禁用（配置 browser_use.allow_eval 可开启）"
        return True, "", ""


    def check_action(self, action: str) -> Tuple[bool, str, str]:
        """特定动作的闸门（当前仅 eval / downloads）。"""
        if action == "eval":
            return self.check_eval()
        return True, "", ""


class ActionLimiter:
    """步数与频次限流（语义与 CU 的 ActionLimiter 同构）。"""

    def __init__(self, max_steps: int = 300, max_actions_per_minute: int = 300):
        self.max_steps = max(1, int(max_steps or 300))
        self.max_actions_per_minute = max(1, int(max_actions_per_minute or 300))
        self.steps = 0
        self._window: List[float] = []


    def begin_step(self) -> Optional[Tuple[str, str]]:
        """进入一步。超限时返回 (code, reason)。"""
        self.steps += 1
        if self.steps > self.max_steps:
            return ("step_limit", f"已达单次任务步数上限 {self.max_steps}，请结束本任务")
        now = time.time()
        self._window = [t for t in self._window if now - t < 60.0]
        if len(self._window) >= self.max_actions_per_minute:
            return ("rate_limit",
                    f"已达每分钟动作上限 {self.max_actions_per_minute}，请稍候")
        self._window.append(now)
        return None


    def reset(self) -> None:
        self.steps = 0
        self._window.clear()
