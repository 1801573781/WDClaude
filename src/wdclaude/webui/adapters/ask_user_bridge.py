"""AskUserQuestion 的 Web 回答注入桥（规格 13.2 D2）。

工作方式：
1. 工具执行时弹出问题 -> 推送 ``ask_user`` 事件（含 request_id / question / choices）；
2. provider 在对应 request_id 的 Event 上阻塞；
3. 前端提交回答 -> ``POST /api/conversations/{id}/answer`` -> 唤醒等待对象；
4. provider 返回「用户原始输入文本」，编号映射与兜底仍由工具内部完成；
5. 超时（默认 10 分钟）返回空文本 -> 按工具既有空输入规则处理。

CLI 不注册 provider，行为逐字不变。
"""

from __future__ import annotations

import threading
import uuid
from typing import Any, Callable, Dict, List, Optional

__all__ = ["AskUserBridge", "get_default_bridge"]


class AskUserBridge:
    """把阻塞式提问转成「事件 + 外部回答」的桥。"""

    DEFAULT_TIMEOUT = 600.0

    def __init__(self, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._timeout = float(timeout)
        self._lock = threading.RLock()
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._events: Dict[str, threading.Event] = {}
        self._answers: Dict[str, str] = {}

    # ---------- 注册到工具 ----------

    def install(self) -> None:
        """把本桥注册为 tools.ask_user_question 的回答来源。

        注册 ``provide_with_active``：工具只传 (question, choices) 两个参数，
        需要由桥自己找到「当前正在执行的会话」的事件总线来推送 ask_user 事件。
        """

        try:
            from ...tools.ask_user_question import set_answer_provider

            set_answer_provider(provide_with_active)
        except Exception:  # noqa: BLE001 - 核心模块不可用时不阻断服务启动
            pass

    def uninstall(self) -> None:
        try:
            from ...tools.ask_user_question import set_answer_provider

            set_answer_provider(None)
        except Exception:  # noqa: BLE001
            pass

    # ---------- provider ----------

    def provide(
        self,
        question: str,
        choices: Optional[List[str]],
        conversation_id: Optional[str] = None,
        emitter: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        timeout: Optional[float] = None,
    ) -> str:
        """由工具调用：推送 ask_user 事件并阻塞等待回答。"""

        request_id = uuid.uuid4().hex[:12]
        event = threading.Event()
        payload = {
            "request_id": request_id,
            "question": str(question or ""),
            "choices": list(choices or []),
            "conversation_id": conversation_id or "",
        }

        with self._lock:
            self._pending[request_id] = payload
            self._events[request_id] = event

        if emitter is not None:
            try:
                emitter("ask_user", payload)
            except Exception:  # noqa: BLE001
                pass

        waited = event.wait(timeout if timeout is not None else self._timeout)

        with self._lock:
            answer = self._answers.pop(request_id, "")
            self._pending.pop(request_id, None)
            self._events.pop(request_id, None)

        if not waited:
            return ""
        return answer

    # ---------- 外部提交回答 ----------

    def submit(self, request_id: str, answer: str) -> bool:
        """提交某个 request_id 的回答，唤醒等待中的工具。"""

        with self._lock:
            event = self._events.get(request_id)
            if event is None:
                return False
            self._answers[request_id] = "" if answer is None else str(answer)
            event.set()
            return True

    def cancel_all(self) -> None:
        """取消全部等待（会话销毁 / 服务关闭时调用）。"""

        with self._lock:
            for request_id, event in list(self._events.items()):
                self._answers.setdefault(request_id, "")
                event.set()

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def list_pending(self, conversation_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """列出待回答的问题（可按会话过滤）。"""

        with self._lock:
            items = list(self._pending.values())
        if conversation_id is None:
            return items
        return [it for it in items if it.get("conversation_id") == conversation_id]


_BRIDGE = AskUserBridge()

# 当前活跃会话（供 provider 默认查找 emit 通道）
_ACTIVE: Dict[str, Any] = {}


def get_default_bridge() -> AskUserBridge:
    """返回全局唯一的回答桥。"""

    return _BRIDGE


def current_conversation_id() -> Optional[str]:
    """返回当前正在执行的会话 id（供无参 provider 使用）。"""

    return _ACTIVE.get("conversation_id")


def set_current_conversation(conversation_id: Optional[str], emitter: Optional[Callable[..., Any]] = None) -> None:
    """登记当前执行会话，便于 provider 推送事件到该会话的事件总线。"""

    if conversation_id is None:
        _ACTIVE.clear()
        return
    _ACTIVE["conversation_id"] = conversation_id
    _ACTIVE["emitter"] = emitter


def provide_with_active(question: str, choices: Optional[List[str]] = None) -> str:
    """provider 实现：使用当前活跃会话的事件总线推送 ask_user。"""

    active_id = current_conversation_id()
    emitter = _ACTIVE.get("emitter")
    return _BRIDGE.provide(question, choices, conversation_id=active_id, emitter=emitter)
