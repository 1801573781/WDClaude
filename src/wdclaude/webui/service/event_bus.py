"""事件总线：线程安全队列 + 环形历史缓冲 + 追加日志。

设计要点（规格 5.1 / 6.2 / 6.3）：
- 引擎在 worker 线程中 push 事件；WebSocket 读循环从队列取出下发。
- 事件外壳：``{"seq": n, "ts": iso, "conversation_id": id, "type": t, "payload": {...}}``。
- 环形缓冲默认 500 条，断线重连按 ``after_seq`` 补齐；持久化交由 EventLog 追加。
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional

__all__ = ["EventBus", "make_event"]

_DEFAULT_HISTORY = 500


def _now_iso() -> str:
    """当前 UTC 时间（毫秒精度，例如 2026-01-01T08:00:00.123Z）。"""

    now = time.time()
    ms = int((now - int(now)) * 1000)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{ms:03d}Z"


def make_event(seq: int, conversation_id: str, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """构造标准事件外壳。"""

    return {
        "seq": int(seq),
        "ts": _now_iso(),
        "conversation_id": conversation_id,
        "type": event_type,
        "payload": payload or {},
    }


class EventBus:
    """单会话事件总线。

    一个事件同时进入：
    1) 订阅者的推送队列（供 WebSocket 下发）；
    2) 环形历史缓冲（供断线补齐）；
    3) 可选的持久化回调（EventLog.append）。
    """

    def __init__(self, conversation_id: str, history_size: int = _DEFAULT_HISTORY) -> None:
        self.conversation_id = conversation_id
        self._history_size = max(1, int(history_size))
        self._lock = threading.RLock()
        self._seq = 0
        self._history: List[Dict[str, Any]] = []
        self._subscribers: List["queue.Queue[Dict[str, Any]]"] = []
        self._persist: Optional[Callable[[Dict[str, Any]], None]] = None

    # ---------- 配置 ----------

    def set_persist_callback(self, callback: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        """设置持久化回调（通常是 EventLog.append）。"""

        self._persist = callback

    # ---------- 发布 ----------

    def push(self, event_type: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """发布一个事件，返回带 seq 的标准事件。"""

        with self._lock:
            self._seq += 1
            event = make_event(self._seq, self.conversation_id, event_type, payload or {})
            self._history.append(event)
            if len(self._history) > self._history_size:
                del self._history[: len(self._history) - self._history_size]
            subscribers = list(self._subscribers)

        for sub in subscribers:
            try:
                sub.put_nowait(event)
            except queue.Full:
                pass

        if self._persist is not None:
            try:
                self._persist(event)
            except Exception:  # noqa: BLE001 - 持久化失败不应影响主流程
                pass

        return event

    def restore_seq(self, value: int) -> None:
        """恢复序号基线（会话内存实例被回收/服务重启后，避免 seq 与日志冲突）。"""

        with self._lock:
            self._seq = max(self._seq, int(value or 0))

    # ---------- 历史回放 ----------

    @property
    def last_seq(self) -> int:
        """当前已发布的最大 seq。"""

        with self._lock:
            return self._seq

    def history(self, after_seq: int = 0) -> List[Dict[str, Any]]:
        """返回 seq 大于 after_seq 的历史事件（环形缓冲范围内）。"""

        with self._lock:
            return [e for e in self._history if int(e.get("seq") or 0) > after_seq]

    def replay(self, after_seq: int = 0) -> List[Dict[str, Any]]:
        """同 history，语义化别名。"""

        return self.history(after_seq)

    # ---------- 订阅 ----------

    def subscribe(self) -> "queue.Queue[Dict[str, Any]]":
        """注册一个订阅者队列（每个 WebSocket 连接一个）。"""

        sub: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=1000)
        with self._lock:
            self._subscribers.append(sub)
        return sub

    def unsubscribe(self, sub: "queue.Queue[Dict[str, Any]]") -> None:
        """注销订阅者队列。"""

        with self._lock:
            if sub in self._subscribers:
                self._subscribers.remove(sub)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)
