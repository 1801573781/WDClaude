"""会话注册表（规格 4.2）。

维护 ``conversation_id -> AgentRuntime``，并负责：
- 会话创建 / 查询 / 删除 / 重命名
- 空闲回收（默认 30 分钟，释放内存中的 QueryLoop，保留对话记录文件）
- 为每个运行时装配事件总线、持久化日志、中断服务与回答桥
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from ..adapters import ask_user_bridge
from ..storage.conversation_store import ConversationStore
from ..storage.event_log import EventLog
from .agent_runtime import AgentRuntime
from .event_bus import EventBus
from .interrupt_service import ExecutionGate, InterruptService, get_execution_gate

__all__ = ["SessionManager", "SessionEntry"]


class SessionEntry:
    """一个会话对应的运行时条目。"""

    def __init__(self, conversation_id: str, runtime: AgentRuntime, bus: EventBus) -> None:
        self.conversation_id = conversation_id
        self.runtime = runtime
        self.event_bus = bus
        self.created_at = time.time()
        self.last_active = time.time()

    def touch(self) -> None:
        self.last_active = time.time()


class SessionManager:
    """会话注册表与生命周期管理。"""

    IDLE_TIMEOUT = 30 * 60  # 30 分钟

    def __init__(
        self,
        store: Optional[ConversationStore] = None,
        event_log: Optional[EventLog] = None,
        interrupt_service: Optional[InterruptService] = None,
        gate: Optional[ExecutionGate] = None,
    ) -> None:
        self.store = store or ConversationStore()
        self.event_log = event_log or EventLog()
        self.interrupts = interrupt_service or InterruptService()
        self.gate = gate or get_execution_gate()
        self._lock = threading.RLock()
        self._sessions: Dict[str, SessionEntry] = {}

    # ---------- 查询 ----------

    def get(self, conversation_id: str) -> Optional[SessionEntry]:
        with self._lock:
            entry = self._sessions.get(conversation_id)
        if entry is not None:
            entry.touch()
        return entry

    def get_or_create(self, conversation_id: str) -> Optional[SessionEntry]:
        """取得运行时会话；若尚未在内存中，则按持久化记录恢复。"""

        entry = self.get(conversation_id)
        if entry is not None:
            return entry
        record = self.store.get(conversation_id)
        if record is None:
            return None
        return self._build_entry(conversation_id)

    def list_ids(self) -> List[str]:
        with self._lock:
            return list(self._sessions.keys())

    def runtime_of(self, conversation_id: str) -> Optional[AgentRuntime]:
        entry = self.get_or_create(conversation_id)
        return entry.runtime if entry else None

    # ---------- 创建 / 删除 ----------

    def create(self, title: str = "新会话", project_root: str = "") -> Dict[str, Any]:
        """新建会话：写对话记录文件并装配运行时。"""

        record = self.store.create(title=title, project_root=project_root)
        conversation_id = str(record["id"])
        self._build_entry(conversation_id)
        return record

    def _build_entry(self, conversation_id: str) -> SessionEntry:
        """构造事件总线 + 持久化回调 + AgentRuntime。"""

        with self._lock:
            existing = self._sessions.get(conversation_id)
            if existing is not None:
                return existing

            bus = EventBus(conversation_id)
            # 恢复序号基线：会话内存实例被回收或服务重启后，seq 必须接着持久化日志继续
            # 递增，否则新事件 seq 与日志中已有 seq 重复，前端会按「seq 不大于 last_seq」
            # 将新事件全部丢弃（表现为界面停在旧内容、消息没有任何反应）
            try:
                bus.restore_seq(self.event_log.last_seq(conversation_id))
            except Exception:  # noqa: BLE001
                pass
            bus.set_persist_callback(lambda ev: self.event_log.append(conversation_id, ev))

            runtime = AgentRuntime(
                conversation_id=conversation_id,
                event_bus=bus,
                store=self.store,
                interrupt_service=self.interrupts,
                gate=self.gate,
            )
            entry = SessionEntry(conversation_id, runtime, bus)
            self._sessions[conversation_id] = entry
            return entry

    def delete(self, conversation_id: str) -> bool:
        """删除会话：回收运行时、清理事件日志、删除对话记录。"""

        with self._lock:
            entry = self._sessions.pop(conversation_id, None)
        if entry is not None:
            try:
                entry.runtime.shutdown()
            except Exception:  # noqa: BLE001
                pass
        self.interrupts.forget(conversation_id)
        self.event_log.clear(conversation_id)
        return self.store.delete(conversation_id)

    def rename(self, conversation_id: str, title: str) -> Optional[Dict[str, Any]]:
        return self.store.rename(conversation_id, title)

    # ---------- 空闲回收 ----------

    def reap_idle(self, now: Optional[float] = None) -> List[str]:
        """回收超过空闲阈值的会话内存实例（保留磁盘记录）。"""

        now = now or time.time()
        reaped: List[str] = []
        with self._lock:
            for cid, entry in list(self._sessions.items()):
                if entry.runtime.status == "running":
                    continue
                if now - entry.last_active < self.IDLE_TIMEOUT:
                    continue
                self._sessions.pop(cid, None)
                reaped.append(cid)
        for cid in reaped:
            try:
                self.interrupts.forget(cid)
            except Exception:  # noqa: BLE001
                pass
        return reaped

    # ---------- 事件历史（断线补齐 / 刷新恢复） ----------

    def events_after(self, conversation_id: str, after_seq: int = 0) -> List[Dict[str, Any]]:
        """合并「环形缓冲 + 持久化日志」，返回 seq 大于 after_seq 的事件。"""

        merged: Dict[int, Dict[str, Any]] = {}
        entry = self.get(conversation_id)
        if entry is not None:
            for event in entry.event_bus.history(after_seq):
                merged[int(event.get("seq") or 0)] = event
        # 磁盘日志只补环形缓冲之外的历史（内存中有的事件已是最新，避免重复下发）
        in_memory = set(merged.keys())
        for event in self.event_log.read(conversation_id, after_seq=after_seq):
            seq = int(event.get("seq") or 0)
            if seq in in_memory:
                continue
            merged[seq] = event
        return [merged[k] for k in sorted(merged.keys())]

    def last_seq(self, conversation_id: str) -> int:
        entry = self.get(conversation_id)
        bus_seq = entry.event_bus.last_seq if entry is not None else 0
        return max(bus_seq, self.event_log.last_seq(conversation_id))

    # ---------- 回答桥 ----------

    def submit_answer(self, conversation_id: str, request_id: str, answer: str) -> bool:
        bridge = ask_user_bridge.get_default_bridge()
        ok = bridge.submit(request_id, answer)
        if ok:
            entry = self.get(conversation_id)
            if entry is not None:
                entry.event_bus.push(
                    "info",
                    {"text": f"已收到用户回答（request_id={request_id}）", "level": "info"},
                )
        return ok

    # ---------- 全局状态 ----------

    def status_snapshot(self) -> Dict[str, Any]:
        """供 /api/health 展示：活跃会话数与串行闸门占用情况。"""

        with self._lock:
            sessions = list(self._sessions.values())
        return {
            "active_sessions": len(sessions),
            "running_sessions": [s.conversation_id for s in sessions if s.runtime.status == "running"],
            "gate_owner": self.gate.owner if self.gate is not None else None,
            "gate_busy": bool(self.gate.is_busy()) if self.gate is not None else False,
        }
