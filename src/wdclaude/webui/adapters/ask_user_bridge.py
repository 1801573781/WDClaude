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
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

__all__ = ["AskUserBridge", "get_default_bridge"]


def _shutdown_mgr() -> Optional[object]:
    """惰性导入全局 shutdown 管理器（中断标志所在）；不可用时返回 None。"""

    try:
        from ...utility import shutdown as shutdown_module  # type: ignore

        return getattr(shutdown_module, "shutdown_mgr", None)
    except Exception:  # noqa: BLE001
        return None


def _is_interrupted() -> bool:
    """全局中断标志是否已置位（等待循环每 0.2 秒检查一次，及时响应停止按钮）。"""

    mgr = _shutdown_mgr()
    if mgr is None:
        return False
    flag = getattr(mgr, "is_interrupted", None)
    try:
        return bool(flag()) if callable(flag) else False
    except Exception:  # noqa: BLE001
        return False


class AskUserBridge:
    """把阻塞式提问转成「事件 + 外部回答」的桥。"""

    DEFAULT_TIMEOUT = 600.0
    # 授权请求（Computer Use 权限）需要用户在场确认，等待上限放宽到 24 小时，
    # 避免用户离开一会儿回来授权已超时失效、任务被当作拒绝
    AUTH_TIMEOUT = 86400.0

    def __init__(self, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._timeout = float(timeout)
        self._lock = threading.RLock()
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._events: Dict[str, threading.Event] = {}
        self._answers: Dict[str, str] = {}
        self._emitters: Dict[str, Optional[Callable[[str, Dict[str, Any]], None]]] = {}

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
            self._emitters[request_id] = emitter

        if emitter is not None:
            try:
                emitter("ask_user", payload)
            except Exception:  # noqa: BLE001
                pass

        # 等待回答：每 0.2 秒轮询一次中断标志，停止按钮能立即结束等待，
        # 不必干等满 10 分钟超时；授权类请求放宽到 AUTH_TIMEOUT
        is_auth = str(question or "").lstrip().startswith("Computer Use")
        if timeout is not None:
            wait = float(timeout)
        elif is_auth:
            wait = max(self._timeout, self.AUTH_TIMEOUT)
        else:
            wait = self._timeout
        deadline = time.time() + wait
        answered = False
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            if event.wait(min(0.2, remaining)):
                answered = True
                break
            if _is_interrupted():
                self._answers.setdefault(request_id, "")
                answered = True
                break

        with self._lock:
            answer = self._answers.pop(request_id, "")
            self._pending.pop(request_id, None)
            self._events.pop(request_id, None)
            self._emitters.pop(request_id, None)

        if not answered:
            # 超时/取消：补发 answer_ack，让已连接的界面收起「等待你的回答」
            if emitter is not None:
                try:
                    emitter(
                        "answer_ack",
                        {"request_id": request_id, "answer": "（等待回答超时，已按未提供输入继续）"},
                    )
                except Exception:  # noqa: BLE001
                    pass
            return ""
        return answer

    def resend_pending(self, conversation_id: str, emitter: Optional[Callable[[str, Dict[str, Any]], None]] = None) -> int:
        """把该会话仍待回答的问题重新推给新连接（刷新/重连后不丢提问）。"""

        if emitter is None:
            return 0
        count = 0
        for payload in self.list_pending(conversation_id):
            request_id = str(payload.get("request_id") or "")
            with self._lock:
                em = self._emitters.get(request_id)
            # 优先用本次传入的新连接回调（新订阅者才会收到补发），旧回调仅作兜底
            target = emitter or em
            try:
                target("ask_user", payload)
                count += 1
            except Exception:  # noqa: BLE001
                continue
        return count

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

# 当前活跃会话（线程局部）：请求线程在 runtime.send() 期间登记，
# worker 线程启动时通过 inherit_context() 继承一份，保证「send 已返回、
# worker 稍后才跑工具」时仍能找到该会话的事件总线（否则 ask_user 事件永远推不出去）。
_CTX = threading.local()

# 跨线程传递用：{thread_ident: (conversation_id, emitter)}
_CONTEXT_BY_THREAD: Dict[int, tuple] = {}


def get_default_bridge() -> AskUserBridge:
    """返回全局唯一的回答桥。"""

    return _BRIDGE


def current_conversation_id() -> Optional[str]:
    """返回当前线程绑定的会话 id（供无参 provider 使用）。"""

    return getattr(_CTX, "conversation_id", None)


def set_current_conversation(conversation_id: Optional[str], emitter: Optional[Callable[..., Any]] = None) -> None:
    """在**当前线程**登记活跃会话（请求线程调用；worker 线程用 inherit_context 继承）。"""

    if conversation_id is None:
        _CTX.conversation_id = None
        _CTX.emitter = None
        _CONTEXT_BY_THREAD.pop(threading.get_ident(), None)
        return
    _CTX.conversation_id = conversation_id
    _CTX.emitter = emitter
    _CONTEXT_BY_THREAD[threading.get_ident()] = (conversation_id, emitter)


def take_context() -> Optional[tuple]:
    """取出当前线程登记的上下文（供 worker 创建前捕获）。"""

    ctx = getattr(_CTX, "conversation_id", None)
    if ctx is None:
        return None
    return (ctx, getattr(_CTX, "emitter", None))


def bind_context(context: Optional[tuple]) -> None:
    """把捕获的上下文绑定到**当前线程**（worker 线程入口调用）。"""

    if not context:
        return
    _CTX.conversation_id = context[0]
    _CTX.emitter = context[1]


def clear_current_thread_context() -> None:
    """清理当前线程的上下文（worker 线程结束时调用，避免线程复用串味）。"""

    _CTX.conversation_id = None
    _CTX.emitter = None
    _CONTEXT_BY_THREAD.pop(threading.get_ident(), None)


def provide_with_active(question: str, choices: Optional[List[str]] = None) -> str:
    """provider 实现：用当前线程绑定的会话事件总线推送 ask_user。"""

    active_id = current_conversation_id()
    emitter = getattr(_CTX, "emitter", None)
    if active_id is None:
        # 兜底：worker 未继承上下文（理论上不会发生），仍以"无会話"方式阻塞等待
        active_id = ""
    return _BRIDGE.provide(question, choices, conversation_id=active_id, emitter=emitter)
