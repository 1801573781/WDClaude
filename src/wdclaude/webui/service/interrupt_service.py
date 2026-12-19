"""会话级中断服务与全局串行执行闸门。

语义区分（规格 4.4 / 决议 D3）：
- CLI 的 Ctrl+C 表达「进程要退出」；Web 的停止按钮表达「结束当前任务，但不退出服务」。
- 引擎在安全检查点只检查 ``shutdown_mgr.is_interrupted()``，因此 Web 中断需
  同步置 shutdown_mgr 的中断标志，任务结束后立即 ``clear_interrupt()``，
  并**严禁**调用 ``run_shutdown()``。
- 由于该标志是进程级的，Phase 1 用全局串行闸门保证同一时刻只有一个会话在执行，
  避免多会话互相干扰。

本模块对 shutdown_mgr 采用「存在即调用」的防御式接入，缺失时降级为本地标志，
保证核心模块不可用时不至于崩溃。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Dict, Iterator, Optional

__all__ = ["InterruptService", "ExecutionGate", "get_execution_gate"]


def _shutdown_mgr() -> Optional[object]:
    """惰性导入全局 shutdown 管理器；不可用时返回 None。"""

    try:
        from ...utility import shutdown as shutdown_module  # type: ignore

        mgr = getattr(shutdown_module, "shutdown_mgr", None)
        return mgr
    except Exception:  # noqa: BLE001
        return None


class InterruptService:
    """维护每个会话的中断标志，并桥接到引擎的安全检查点。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._flags: Dict[str, threading.Event] = {}
        self._active_conversation: Optional[str] = None

    # ---------- 标志管理 ----------

    def _flag(self, conversation_id: str) -> threading.Event:
        with self._lock:
            flag = self._flags.get(conversation_id)
            if flag is None:
                flag = threading.Event()
                self._flags[conversation_id] = flag
            return flag

    def is_interrupted(self, conversation_id: str) -> bool:
        return self._flag(conversation_id).is_set()

    def clear(self, conversation_id: str) -> None:
        """清除该会话的中断标志。"""

        self._flag(conversation_id).clear()
        if self._active_conversation == conversation_id:
            self._clear_engine_flag()

    def request(self, conversation_id: str) -> bool:
        """请求中断某个会话的当前任务；返回该会话是否确实在执行中。"""

        self._flag(conversation_id).set()
        with self._lock:
            active = self._active_conversation == conversation_id
        if active:
            self._set_engine_flag()
        return active

    # ---------- 与引擎安全检查点的桥接 ----------

    def _set_engine_flag(self) -> None:
        mgr = _shutdown_mgr()
        if mgr is None:
            return
        for name in ("request_interrupt", "set_interrupt", "interrupt"):
            fn = getattr(mgr, name, None)
            if callable(fn):
                try:
                    fn()
                    return
                except Exception:  # noqa: BLE001
                    return
        for attr in ("_interrupted", "interrupted"):
            if hasattr(mgr, attr):
                try:
                    setattr(mgr, attr, True)
                    return
                except Exception:  # noqa: BLE001
                    return

    def _clear_engine_flag(self) -> None:
        mgr = _shutdown_mgr()
        if mgr is None:
            return
        clear_fn = getattr(mgr, "clear_interrupt", None)
        if callable(clear_fn):
            try:
                clear_fn()
                return
            except Exception:  # noqa: BLE001
                return
        event = getattr(mgr, "interrupt_event", None)
        if event is not None and hasattr(event, "clear"):
            try:
                event.clear()
                return
            except Exception:  # noqa: BLE001
                return
        for attr in ("_interrupted", "interrupted"):
            if hasattr(mgr, attr):
                try:
                    setattr(mgr, attr, False)
                    return
                except Exception:  # noqa: BLE001
                    return

    # ---------- 执行区间 ----------

    @contextmanager
    def executing(self, conversation_id: str) -> Iterator[None]:
        """标记某会话进入执行态；退出时清理中断标志。"""

        with self._lock:
            self._active_conversation = conversation_id
            self._flags[conversation_id] = threading.Event()
        try:
            yield
        finally:
            with self._lock:
                self._active_conversation = None
            self._flag(conversation_id).clear()
            self._clear_engine_flag()

    def forget(self, conversation_id: str) -> None:
        """移除会话的中断标志（会话被删除时调用）。"""

        with self._lock:
            self._flags.pop(conversation_id, None)


class ExecutionGate:
    """全局串行执行闸门（决议 D3）。

    同一时刻只允许一个会话执行 Query 或长命令；其余会话进入排队。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._owner: Optional[str] = None
        self._depth = 0

    @property
    def owner(self) -> Optional[str]:
        return self._owner

    def is_busy(self) -> bool:
        return self._owner is not None

    def try_acquire(self, conversation_id: str) -> bool:
        """非阻塞获取闸门；已被占用时返回 False。"""

        if not self._lock.acquire(blocking=False):
            return False
        self._owner = conversation_id
        self._depth = 1
        return True

    def acquire(self, conversation_id: str, timeout: Optional[float] = None) -> bool:
        """阻塞获取闸门（Phase 1 使用排队语义）。"""

        acquired = self._lock.acquire(timeout=timeout) if timeout is not None else self._lock.acquire()
        if acquired:
            self._owner = conversation_id
            self._depth = 1
        return acquired

    def release(self) -> None:
        """释放闸门。"""

        self._owner = None
        self._depth = 0
        try:
            self._lock.release()
        except RuntimeError:
            pass

    @contextmanager
    def hold(self, conversation_id: str) -> Iterator[None]:
        """推荐用法：``with gate.hold(sid): ...``。"""

        self.acquire(conversation_id)
        try:
            yield
        finally:
            self.release()


_GATE = ExecutionGate()


def get_execution_gate() -> ExecutionGate:
    """返回全局唯一的串行闸门。"""

    return _GATE
