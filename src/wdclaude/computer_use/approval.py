"""权限与安全（Computer Use，设计稿第六章 + 附录 C）。

包含四块纯逻辑能力（不碰 COM、不依赖 CLI）：

1. 三级能力等级（L0 观察者 / L1 操作者(默认) / L2 自动），配置决定上限，
   运行时只能往下收紧。
2. 应用级授权模型：授权键 = 可执行文件路径（辅以签名者与版本，显示名可伪造）；
   决策三档 = 本次允许 / 本会话允许 / 永久记住（持久化 grants.json）。
3. 拒绝清单（deny list）优先于允许清单，默认含密码管理器、支付/网银、
   系统设置关键项；配置可增删。
4. 破坏性动作分类（提交表单/发送消息/确认支付/删除/关闭未保存文档）
   默认需二次确认；密码框一律拒绝写入。
5. 审计日志：B/.wdclaude/log/computer_use/audit.jsonl，只记语义 + 目标 + 结果 + 时间，
   默认不落盘截图；输入文本按密钥样式正则脱敏。

授权确认的「询问用户」动作由 CLI 层注入回调完成（providers 不 import CLI）。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# ------------------------------------------------------------------
# 常量：能力等级
# ------------------------------------------------------------------
LEVEL_L0 = "L0"   # 观察者
LEVEL_L1 = "L1"   # 操作者（默认）
LEVEL_L2 = "L2"   # 自动

_LEVEL_ORDER = {LEVEL_L0: 0, LEVEL_L1: 1, LEVEL_L2: 2}

# 授权授予档位
GRANT_ONCE = "once"
GRANT_SESSION = "session"
GRANT_ALWAYS = "always"
GRANT_DENIED = "denied"

# 动作类别
CAT_OBSERVE = "observe"
CAT_MODE = "mode_action"
CAT_INPUT = "input_action"
CAT_WINDOW = "window_action"
CAT_LAUNCH = "launch_app"
CAT_DESTRUCTIVE = "destructive"

# 需要「系统鼠标键盘」授权才能做的动作类别
_INPUT_REQUIRING = frozenset({CAT_INPUT})

# 输入授权在 grants.json 中的特殊键（永久记住时持久化）
_SYSTEM_INPUT_KEY = "__system_input__"

# 默认拒绝清单（按可执行文件名/路径关键词匹配）
DEFAULT_DENY_LIST = [
    "keepass", "1password", "bitwarden", "lastpass", "enpass", "dashlane",
    "mstsc", "bank", "alipay", "wechatpay", "paypal", "onlineservice",
    "consent.exe", "logonui.exe",
]

# 破坏性动作语义关键词（角色/名称命中即需二次确认）
DESTRUCTIVE_KEYWORDS = (
    "delete", "remove", "delete all", "confirm", "submit", "send", "post",
    "pay", "purchase", "checkout", "place order", "commit", "format",
    "shutdown", "restart", "uninstall", "truncate", "覆盖", "删除", "确认",
    "支付", "付款", "提交", "发送", "关闭", "退出", "格式化", "卸载",
)

# 密钥样式脱敏正则（审计日志用）
_SECRET_RE = re.compile(
    r"(?i)(password|passwd|pwd|secret|token|api[_-]?key|authorization)"
    r"\s*[:=]\s*([^\s,;\"']+)"
)


def truncate_for_log(text: str, max_chars: int = 200) -> str:
    """审计文本截断（避免日志爆炸）。"""
    if text is None:
        return ""
    s = str(text).replace("\r", " ").replace("\n", " ")
    return s if len(s) <= max_chars else s[: max_chars - 1] + "…"


def sanitize_secrets(text: str) -> str:
    """按密钥样式正则脱敏（如 password=xxx → password=***）。"""
    if not text:
        return ""
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}=***", str(text))


def classify_action_category(method: str) -> str:
    """把 IPC 方法名映射为动作类别。"""
    m = (method or "").strip().lower()
    if m in ("list_windows", "observe", "query_elements", "wait_for",
             "security_probe", "capabilities", "handshake", "summary"):
        return CAT_OBSERVE
    if m == "mode_action":
        return CAT_MODE
    if m == "input_action":
        return CAT_INPUT
    if m == "window_action":
        return CAT_WINDOW
    if m == "launch_app":
        return CAT_LAUNCH
    return CAT_OBSERVE


def is_destructive(role: str = "", name: str = "", action: str = "",
                   extra_text: str = "") -> bool:
    """破坏性动作分类（默认授权等级下需二次确认）。

    规则：角色/名称/动作/元素文本中命中任一破坏性关键词即视为破坏性。
    """
    haystack = " ".join(str(x or "") for x in (role, name, action, extra_text)).lower()
    return any(kw in haystack for kw in DESTRUCTIVE_KEYWORDS)


def is_password_node(node: Dict[str, Any]) -> bool:
    """密码框判定（IsPassword / PasswordBox）。"""
    if not isinstance(node, dict):
        return False
    if node.get("is_password") or node.get("isPassword"):
        return True
    role = str(node.get("role") or node.get("control_type") or "").lower()
    return "password" in role


# ------------------------------------------------------------------
# 授权记录
# ------------------------------------------------------------------
@dataclass
class GrantRecord:
    """单条应用授权记录。键 = exe 路径（辅以签名者与版本）。"""

    exe: str
    scope: str = GRANT_ONCE          # once / session / always
    signer: str = ""
    version: str = ""
    granted_at: float = field(default_factory=time.time)
    categories: List[str] = field(default_factory=list)


class GrantStore:
    """授予记录存储与持久化（grants.json 可撤销，按 exe 键）。

    格式：
    {
      "version": 1,
      "grants": {
        "c:/windows/system32/notepad.exe": {
          "scope": "always", "signer": "", "version": "10.0",
          "granted_at": 1735000000, "categories": ["mode_action"]
        }
      }
    }
    """


    def __init__(self, file_path: Optional[Path] = None):
        self.file_path = Path(file_path) if file_path else None
        self._grants: Dict[str, GrantRecord] = {}
        self.load()


    # ---------------- 持久化 ----------------
    def load(self) -> None:
        self._grants.clear()
        if not self.file_path or not self.file_path.is_file():
            return
        try:
            raw = json.loads(self.file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return
        grants = raw.get("grants") if isinstance(raw, dict) else None
        if not isinstance(grants, dict):
            return
        for exe, item in grants.items():
            if not isinstance(item, dict):
                continue
            self._grants[self._norm(exe)] = GrantRecord(
                exe=str(exe),
                scope=str(item.get("scope") or GRANT_ALWAYS),
                signer=str(item.get("signer") or ""),
                version=str(item.get("version") or ""),
                granted_at=float(item.get("granted_at") or 0.0),
                categories=list(item.get("categories") or []),
            )


    def save(self) -> None:
        if not self.file_path:
            return
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "grants": {
                    key: {
                        "scope": rec.scope,
                        "signer": rec.signer,
                        "version": rec.version,
                        "granted_at": rec.granted_at,
                        "categories": list(rec.categories),
                    }
                    for key, rec in self._grants.items()
                },
            }
            self.file_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass


    @staticmethod
    def _norm(exe: str) -> str:
        return str(exe or "").strip().replace("\\", "/").lower()


    # ---------------- 授予 / 查询 / 撤销 ----------------
    def grant(self, exe: str, scope: str, signer: str = "", version: str = "",
              categories: Optional[List[str]] = None) -> GrantRecord:
        key = self._norm(exe)
        rec = GrantRecord(
            exe=str(exe),
            scope=scope if scope in (GRANT_ONCE, GRANT_SESSION, GRANT_ALWAYS,
                                     GRANT_DENIED) else GRANT_ONCE,
            signer=signer or "",
            version=version or "",
            categories=list(categories or []),
        )
        self._grants[key] = rec
        if rec.scope == GRANT_ALWAYS:
            self.save()
        return rec


    def get(self, exe: str) -> Optional[GrantRecord]:
        return self._grants.get(self._norm(exe))


    def revoke(self, exe: str) -> bool:
        key = self._norm(exe)
        existed = self._grants.pop(key, None) is not None
        if existed:
            self.save()
        return existed


    def clear_session(self) -> None:
        """会话结束：清理 session/once 档授予（always 保留）。"""
        for key in list(self._grants.keys()):
            if self._grants[key].scope in (GRANT_ONCE, GRANT_SESSION):
                self._grants.pop(key, None)


    def list_grants(self) -> List[Dict[str, Any]]:
        return [
            {
                "exe": rec.exe,
                "scope": rec.scope,
                "signer": rec.signer,
                "version": rec.version,
                "categories": list(rec.categories),
            }
            for rec in self._grants.values()
            if not str(rec.exe or "").startswith("__")
        ]


# ------------------------------------------------------------------
# 授权状态机
# ------------------------------------------------------------------
@dataclass
class ApprovalDecision:
    """一次授权判定的结果。"""

    allowed: bool
    code: str = ""                     # 拒绝时的错误码（policy_denied / deny_listed ...）
    reason: str = ""                   # 人类可读原因
    needs_confirmation: bool = False   # 是否需要二次确认（破坏性动作）
    grant_scope: str = ""              # 命中的授予档（once/session/always）
    request_prompt: str = ""           # 需要用户确认时的请求文本（含 exe/签名者/标题/类别）


class ApprovalManager:
    """三级能力 + 应用级授权的统一判定入口。

    - max_level 来自配置（默认 L1），运行时只能往下收紧
    - 决策顺序（附录 C.2）：locked_desktop / elevated_window / deny_listed /
      policy_denied → needs_confirmation → 放行
    - 「询问用户」通过 ask_callback 注入（CLI 层注册；未注册时保守拒绝）
    """


    def __init__(self, max_level: str = LEVEL_L1,
                 grants_file: Optional[Path] = None,
                 deny_list: Optional[List[str]] = None,
                 ask_callback: Optional[Callable[[str, List[str]], str]] = None,
                 auto_confirm_destructive: bool = False,
                 audit_log_path: Optional[Path] = None,
                 audit_screenshots: bool = False):
        self.max_level = max_level if max_level in _LEVEL_ORDER else LEVEL_L1
        self.grants = GrantStore(grants_file)
        base_deny = [str(x).lower() for x in (deny_list if deny_list else DEFAULT_DENY_LIST)]
        self._deny_list = [x for x in base_deny if x]
        self._ask_callback = ask_callback
        self.auto_confirm_destructive = bool(auto_confirm_destructive)
        self.audit = AuditLogger(audit_log_path, store_screenshots=audit_screenshots)
        # 会话内「允许系统鼠标键盘」开关（输入注入授权）
        self._system_input_granted = False
        # 永久记住的输入授权（grants.json 特殊键 __system_input__）开机自动生效
        try:
            persisted = self.grants.get(_SYSTEM_INPUT_KEY)
            if persisted is not None and persisted.scope == GRANT_ALWAYS:
                self._system_input_granted = True
        except Exception:
            pass


    # ---------------- 等级 ----------------
    def effective_level(self) -> str:
        return self.max_level


    def set_level(self, level: str) -> str:
        """运行时收紧/调整能力等级（不得超过配置上限）。"""
        if level not in _LEVEL_ORDER:
            return self.max_level
        if _LEVEL_ORDER[level] > _LEVEL_ORDER[self.max_level]:
            return self.max_level
        self.max_level = level
        return self.max_level


    def grant_system_input(self, scope: str = GRANT_SESSION) -> None:
        """授予「允许请求系统鼠标键盘」。

        scope: session（仅本次会话）/ always（永久记住，写入 grants.json）。
        """
        self._system_input_granted = True
        if scope == GRANT_ALWAYS:
            try:
                self.grants.grant(_SYSTEM_INPUT_KEY, GRANT_ALWAYS,
                                  categories=[CAT_INPUT])
            except Exception:
                pass


    def has_system_input(self) -> bool:
        return self._system_input_granted


    def ensure_system_input(
        self,
        *,
        exe: str = "",
        title: str = "",
        signer: str = "",
        version: str = "",
        category: str = CAT_INPUT,
        request_detail: str = "",
    ) -> ApprovalDecision:
        """需要输入注入时确认「系统鼠标键盘」授权（会话级跨应用授权）。

        未授权时弹一次授权请求（允许本次 / 本会话允许 / 永久记住 / 拒绝），
        而不是直接拒绝让用户自己去敲 /computer allow-input。
        """
        if self._system_input_granted:
            return ApprovalDecision(allowed=True, grant_scope=GRANT_SESSION,
                                    reason="已授权系统鼠标键盘")
        prompt = self.build_system_input_prompt(
            exe=exe, title=title, signer=signer, version=version,
            category=category, request_detail=request_detail,
        )
        answer = self._ask_user(prompt, ["允许本次", "本会话允许", "永久记住", "拒绝"])
        scope = self._scope_from_answer(answer)
        if not scope:
            return ApprovalDecision(
                allowed=False, code="policy_denied",
                reason=(
                    "用户拒绝授权「允许请求系统鼠标键盘」。如仍需输入，"
                    "可在 /computer 命令中执行 allow-input。"
                ),
                request_prompt=prompt,
            )
        self.grant_system_input(GRANT_ALWAYS if scope == GRANT_ALWAYS else GRANT_SESSION)
        return ApprovalDecision(
            allowed=True,
            grant_scope=GRANT_ALWAYS if scope == GRANT_ALWAYS else GRANT_SESSION,
            reason="用户已授权系统鼠标键盘",
        )


    @staticmethod
    def build_system_input_prompt(*, exe: str, title: str, signer: str,
                                  version: str, category: str,
                                  request_detail: str = "") -> str:
        return (
            "Computer Use 申请系统鼠标键盘权限：\n"
            f"  可执行文件：{exe or '（未知）'}\n"
            f"  签名者：{signer or '（未知/未签名）'}"
            f"{'  版本：' + version if version else ''}\n"
            f"  窗口标题：{title or '（无标题）'}\n"
            f"  动作类别：{category}\n"
            f"  动作说明：{request_detail or '（无）'}\n"
            "请选择：允许本次 / 本会话允许 / 永久记住 / 拒绝"
        )


    # ---------------- 拒绝清单 ----------------
    def is_denied(self, exe: str, title: str = "") -> bool:
        target = f"{exe or ''} {title or ''}".lower()
        return any(word in target for word in self._deny_list)


    def add_deny(self, keyword: str) -> None:
        kw = str(keyword or "").strip().lower()
        if kw and kw not in self._deny_list:
            self._deny_list.append(kw)


    def remove_deny(self, keyword: str) -> bool:
        kw = str(keyword or "").strip().lower()
        if kw in self._deny_list:
            self._deny_list.remove(kw)
            return True
        return False


    def deny_list(self) -> List[str]:
        return list(self._deny_list)


    # ---------------- 主判定 ----------------
    def check(self, *, method: str, exe: str = "", title: str = "",
              signer: str = "", version: str = "",
              elevated: bool = False, locked: bool = False,
              secure_desktop: bool = False,
              destructive: bool = False,
              is_password_target: bool = False,
              category: Optional[str] = None,
              request_detail: str = "") -> ApprovalDecision:
        """判定一次动作是否允许。

        Args:
            method: IPC 方法名
            exe: 目标窗口进程可执行路径
            title: 窗口标题（用于展示与拒绝清单匹配）
            elevated: 目标进程完整性级别高于自身
            locked / secure_desktop: 锁屏 / 安全桌面
            destructive: 是否破坏性动作（已由调用方或本模块分类）
            is_password_target: 目标为密码框（一律拒绝写入）
            category: 动作类别（默认按 method 推导）
        """
        cat = category or classify_action_category(method)
        level = self.max_level

        # 1) 锁屏 / 安全桌面：一律拒绝
        if locked or secure_desktop:
            return ApprovalDecision(
                allowed=False, code="locked_desktop",
                reason="当前为锁屏或安全桌面（UAC）界面，无法也不允许操作，请用户先处理。",
            )

        # 2) 观察类：L0 即允许
        if cat == CAT_OBSERVE:
            return ApprovalDecision(allowed=True, code="", reason="观察类动作")

        # 3) 高权限窗口：拒绝并说明（不做提权重试）
        if elevated:
            return ApprovalDecision(
                allowed=False, code="elevated_window",
                reason=(
                    f"窗口「{title or exe}」以更高权限运行（UIPI 限制），"
                    f"普通权限进程无法向其注入输入或调用模式；请改用普通权限窗口，"
                    f"或以相同权限运行 WDClaude（不建议提权）。"
                ),
            )

        # 4) 拒绝清单优先
        if self.is_denied(exe, title):
            return ApprovalDecision(
                allowed=False, code="deny_listed",
                reason=f"目标应用命中拒绝清单（安全策略），已拒绝：{exe or title}",
            )

        # 5) 密码框：一律拒绝写入
        if is_password_target:
            return ApprovalDecision(
                allowed=False, code="password_field",
                reason="目标是密码框（IsPassword/PasswordBox），按策略一律拒绝写入。",
            )

        # 6) L0 等级只能观察
        if level == LEVEL_L0:
            return ApprovalDecision(
                allowed=False, code="policy_denied",
                reason="当前能力等级为 L0（仅观察），不允许执行动作类操作。",
            )

        # 7) 输入注入类：需「允许系统鼠标键盘」授权（未授权则弹窗询问一次）
        if cat in _INPUT_REQUIRING and not self._system_input_granted:
            self.audit.write(action=method, target=f"{exe} / {title}",
                             result="needs_system_input_grant", detail=request_detail)
            return self.ensure_system_input(
                exe=exe, title=title, signer=signer, version=version,
                category=cat, request_detail=request_detail,
            )

        # 8) 破坏性动作：默认需二次确认（L2 也需确认，除非配置显式关闭）
        if destructive and not self.auto_confirm_destructive:
            prompt = self.build_confirmation_prompt(
                exe=exe, title=title, signer=signer, category=cat,
                request_detail=request_detail,
            )
            confirmed = self._ask_user(prompt, ["允许本次", "本会话允许", "永久记住", "拒绝"])
            if not confirmed:
                return ApprovalDecision(
                    allowed=False, code="needs_confirmation",
                    reason="破坏性动作未获得用户确认，已取消。",
                    needs_confirmation=True, request_prompt=prompt,
                )
            # 用户确认破坏性动作：按档位写入授予
            scope = self._scope_from_answer(confirmed)
            if not scope:
                return ApprovalDecision(
                    allowed=False, code="needs_confirmation",
                    reason="用户拒绝破坏性动作，已取消。",
                    needs_confirmation=True, request_prompt=prompt,
                )
            self.grants.grant(exe or title, scope, signer=signer, version=version,
                              categories=[cat])
            return ApprovalDecision(allowed=True, grant_scope=scope,
                                    reason="破坏性动作已获用户确认")

        # 9) 应用级授权检查
        rec = self.grants.get(exe) if exe else None
        if rec is not None and rec.scope == GRANT_DENIED:
            return ApprovalDecision(
                allowed=False, code="policy_denied",
                reason=f"用户此前已拒绝该应用：{exe}",
            )
        if rec is not None and rec.scope in (GRANT_SESSION, GRANT_ALWAYS):
            return ApprovalDecision(allowed=True, grant_scope=rec.scope,
                                    reason=f"命中 {rec.scope} 授权")

        # L2（自动）：授权过的应用不再逐次询问；未授权仍需一次授权
        if level == LEVEL_L2 and rec is not None:
            return ApprovalDecision(allowed=True, grant_scope=rec.scope,
                                    reason="L2 自动档，已授权应用直接放行")

        # 10) 未授权应用：请求用户授权（含 exe / 签名者 / 标题 / 动作类别）
        prompt = self.build_grant_prompt(
            exe=exe, title=title, signer=signer, version=version,
            category=cat, request_detail=request_detail,
        )
        answer = self._ask_user(prompt, ["允许本次", "本会话允许", "永久记住", "拒绝"])
        scope = self._scope_from_answer(answer)
        if not scope:
            # 拒绝：记入 session（不持久化，避免永久封杀误判）
            if exe:
                self.grants.grant(exe, GRANT_DENIED, signer=signer, version=version,
                                  categories=[cat])
            return ApprovalDecision(
                allowed=False, code="policy_denied",
                reason="用户拒绝授权该应用的操作，已取消。",
                request_prompt=prompt,
            )
        if exe:
            self.grants.grant(exe, scope, signer=signer, version=version,
                              categories=[cat])
        return ApprovalDecision(allowed=True, grant_scope=scope,
                                reason=f"用户授权（{scope}）")


    # ---------------- 授权交互辅助 ----------------
    @staticmethod
    def build_grant_prompt(*, exe: str, title: str, signer: str, version: str,
                           category: str, request_detail: str = "") -> str:
        return (
            "Computer Use 申请操作权限：\n"
            f"  可执行文件：{exe or '（未知）'}\n"
            f"  签名者：{signer or '（未知/未签名）'}"
            f"{'  版本：' + version if version else ''}\n"
            f"  窗口标题：{title or '（无标题）'}\n"
            f"  动作类别：{category}\n"
            f"  动作说明：{request_detail or '（无）'}\n"
            "请选择：允许本次 / 本会话允许 / 永久记住 / 拒绝"
        )


    @staticmethod
    def build_confirmation_prompt(*, exe: str, title: str, signer: str,
                                  category: str, request_detail: str = "") -> str:
        return (
            "Computer Use 需要确认破坏性动作（提交/发送/确认/支付/删除类）：\n"
            f"  可执行文件：{exe or '（未知）'}\n"
            f"  签名者：{signer or '（未知/未签名）'}\n"
            f"  窗口标题：{title or '（无标题）'}\n"
            f"  动作类别：{category}\n"
            f"  动作说明：{request_detail or '（无）'}\n"
            "请选择：允许本次 / 本会话允许 / 永久记住 / 拒绝"
        )


    @staticmethod
    def _scope_from_answer(answer: str) -> str:
        """把用户回答映射为授予档；无法判定或拒绝返回空串。"""
        text = (str(answer or "")).strip().lower()
        if not text:
            return ""
        # 否定优先
        if any(w in text for w in ("拒绝", "不允许", "不行", "不要", "取消")):
            return ""
        if text in ("no", "n", "cancel", "deny", "abort"):
            return ""
        if any(w in text for w in ("永久", "记住", "以后", "总是", "always")):
            return GRANT_ALWAYS
        if any(w in text for w in ("本会话", "本次会话", "会话", "session")):
            return GRANT_SESSION
        if any(w in text for w in ("允许", "确认", "同意", "可以", "好", "是")):
            return GRANT_ONCE
        if text in ("yes", "y", "ok", "okay", "allow"):
            return GRANT_ONCE
        return ""


    def _ask_user(self, prompt: str, choices: List[str]) -> str:
        """请求用户确认。未注册回调时保守拒绝（返回空串）。"""
        if self._ask_callback is None:
            return ""
        try:
            return str(self._ask_callback(prompt, choices) or "")
        except Exception:
            return ""


    def set_ask_callback(self, cb: Optional[Callable[[str, List[str]], str]]) -> None:
        self._ask_callback = cb


    # ---------------- 会话清理 ----------------
    def end_session(self) -> None:
        """会话结束：清理 session/once 档授予与一次性开关。"""
        self.grants.clear_session()
        self._system_input_granted = False


# ------------------------------------------------------------------
# 审计日志
# ------------------------------------------------------------------
class AuditLogger:
    """审计日志写入（audit.jsonl）。

    只记：时间、动作语义、目标、结果、可选细节（脱敏后）。
    **默认不落盘截图**；调试开关（store_screenshots=True）开启时才记录，
    并在条目中标注 sensitive=true。
    """

    def __init__(self, file_path: Optional[Path] = None,
                 store_screenshots: bool = False):
        self.file_path = Path(file_path) if file_path else None
        self.store_screenshots = bool(store_screenshots)


    def write(self, *, action: str, target: str = "", result: str = "",
              detail: str = "", error_code: str = "", screenshot: str = "") -> None:
        if not self.file_path:
            return
        entry: Dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "action": truncate_for_log(action, 60),
            "target": truncate_for_log(target, 200),
            "result": truncate_for_log(result, 80),
        }
        if error_code:
            entry["error_code"] = truncate_for_log(error_code, 60)
        if detail:
            entry["detail"] = truncate_for_log(sanitize_secrets(detail), 300)
        if screenshot and self.store_screenshots:
            entry["screenshot"] = truncate_for_log(screenshot, 200)
            entry["sensitive"] = True
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            with self.file_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass


    def read_recent(self, limit: int = 50) -> List[Dict[str, Any]]:
        """读取最近 N 条审计记录（/computer audit 用）。"""
        if not self.file_path or not self.file_path.is_file():
            return []
        try:
            lines = self.file_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return []
        out: List[Dict[str, Any]] = []
        for line in lines[-max(1, int(limit)):]:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out


# ------------------------------------------------------------------
# 限流（步数 / 单位时间动作数 / 重复动作断路）
# ------------------------------------------------------------------
class ActionLimiter:
    """全局限流：步数上限、单位时间动作数上限、重复观测+动作断路。"""

    def __init__(self, max_steps: int = 60, max_actions_per_minute: int = 120,
                 repeat_limit: int = 2):
        self.max_steps = max(1, int(max_steps))
        self.max_actions_per_minute = max(1, int(max_actions_per_minute))
        self.repeat_limit = max(1, int(repeat_limit))
        self._steps = 0
        self._action_times: List[float] = []
        self._last_sig: Optional[Tuple[str, str]] = None
        self._repeat_count = 0


    def reset(self) -> None:
        self._steps = 0
        self._action_times.clear()
        self._last_sig = None
        self._repeat_count = 0


    def step_count(self) -> int:
        return self._steps


    def begin_step(self) -> Optional[ApprovalDecision]:
        """开始一个新动作步；超限返回拒绝决策。"""
        if self._steps >= self.max_steps:
            return ApprovalDecision(
                allowed=False, code="step_limit",
                reason=f"已达步数上限（{self.max_steps}），终止本任务；历史步骤摘要已保留。",
            )
        now = time.time()
        self._action_times = [t for t in self._action_times if now - t < 60.0]
        if len(self._action_times) >= self.max_actions_per_minute:
            return ApprovalDecision(
                allowed=False, code="step_limit",
                reason=f"单位时间动作数超过上限（{self.max_actions_per_minute}/分钟），终止本任务。",
            )
        self._steps += 1
        self._action_times.append(now)
        return None


    def record_signature(self, snapshot_hash: str, action_sig: str) -> Optional[ApprovalDecision]:
        """连续两帧观测哈希相同且动作重复 → 强制终止（CU 语义断路）。"""
        sig = (str(snapshot_hash or ""), str(action_sig or ""))
        if self._last_sig is not None and self._last_sig == sig and sig[0]:
            self._repeat_count += 1
        else:
            self._repeat_count = 1
        self._last_sig = sig
        if self._repeat_count >= self.repeat_limit:
            return ApprovalDecision(
                allowed=False, code="repeat_limit",
                reason=(
                    f"连续 {self._repeat_count} 次观测快照与动作均相同（界面无变化），"
                    f"判定为无效重复动作，强制终止以避免死循环。"
                ),
            )
        return None
