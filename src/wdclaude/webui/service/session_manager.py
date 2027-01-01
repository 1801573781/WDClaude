"""会话注册表（规格 4.2）。

维护 ``conversation_id -> AgentRuntime``，并负责：
- 会话创建 / 查询 / 删除 / 重命名
- 空闲回收（默认 30 分钟，释放内存中的 QueryLoop，保留对话记录文件）
- 为每个运行时装配事件总线、持久化日志、中断服务与回答桥
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from ..adapters import ask_user_bridge
from ..storage import is_internal_path
from ..storage.conversation_store import ConversationStore
from ..storage.event_log import EventLog
from .agent_runtime import AgentRuntime
from .event_bus import EventBus
from .history_restore import rebuild_history_messages
from .interrupt_service import ExecutionGate, InterruptService, get_execution_gate

logger = logging.getLogger(__name__)

__all__ = ["SessionManager", "SessionEntry"]


def _is_internal_artifact_event(event: Dict[str, Any]) -> bool:
    """产物事件是否指向 WDClaude 自身源码/运行数据（属于脏数据，回放时过滤）。"""

    if not isinstance(event, dict) or event.get("type") != "artifact":
        return False
    payload = event.get("payload") or {}
    path = payload.get("path") if isinstance(payload, dict) else ""
    return bool(path) and is_internal_path(str(path))


def _reset_session_scoped_state() -> None:
    """重置进程级「会话态」单例（新建会话时调用）。

    这些状态是进程级单例，不会随新会话自动清空；不重置的话，新会话会继承
    上一个会话已耗尽的配额与残留状态（view_image 会话级熔断、web_search
    单任务检索次数、Computer Use 的 ref 表 / 授权 / 辅助进程），表现为
    「新建会话后能力一上手就用不了」。

    与 QueryLoop.new_session() 的第 5~7 步等价，保证「新建会话」与
    「/new session」在会话态层面完全一致。
    """

    try:
        from wdclaude.vision import reset_vision_runtime

        reset_vision_runtime()
    except Exception:  # noqa: BLE001
        pass
    try:
        from wdclaude.tools.web_search import reset_session_counters

        reset_session_counters()
    except Exception:  # noqa: BLE001
        pass
    try:
        from wdclaude.llm_tool.registry import tool_registry

        provider = tool_registry.get_provider_of("cua_observe")
        if provider is not None and hasattr(provider, "end_session"):
            provider.end_session()
    except Exception:  # noqa: BLE001
        pass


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
        _reset_session_scoped_state()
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
            # 续接历史会话：内存实例不存在（服务重启或首次加载）时，用事件日志
            # 把旧对话重建进 QueryLoop 的 api_messages，避免「界面有历史、模型没历史」
            self._restore_history(conversation_id, runtime)
            entry = SessionEntry(conversation_id, runtime, bus)
            self._sessions[conversation_id] = entry
            return entry

    def _restore_history(self, conversation_id: str, runtime: AgentRuntime) -> int:
        """把事件日志重建的历史消息注入 runtime 的 QueryLoop 上下文。

        返回注入的消息条数；失败时静默降级（不影响会话可用）。
        已注入过（``runtime.history_restored`` 为 True）或已有上下文时不重复注入。
        """

        try:
            if getattr(runtime, "history_restored", False):
                return 0
            loop = runtime.query_loop
            if loop is None:
                return 0
            api_messages = getattr(loop, "api_messages", None)
            if api_messages is None:
                return 0
            initial_count = int(getattr(api_messages, "_initial_msg_count", 0) or 0)
            current = api_messages.get_msg()
            # 当前 query_loop 若是刚创建的，api_messages 只剩系统/项目上下文
            if len(current) > initial_count:
                runtime.history_restored = True
                return 0
            events = self.event_log.read(conversation_id, after_seq=0)
            messages = rebuild_history_messages(events)
            if not messages:
                runtime.history_restored = True
                return 0
            for message in messages:
                if message.get("role") == "assistant":
                    api_messages.append_llm_response(message.get("content", ""))
                else:
                    api_messages.append_micro_info("user", message.get("content", ""))
            runtime.history_restored = True
            logger.info(
                "已为会话 %s 重建历史上下文：%d 条消息（%d 个事件）",
                conversation_id,
                len(messages),
                len(events),
            )
            return len(messages)
        except Exception as exc:  # noqa: BLE001
            logger.warning("重建历史上下文失败（会话 %s）：%s", conversation_id, exc)
            return 0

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

    def remove_artifacts(
        self, conversation_id: str, path: str = "", all_items: bool = False
    ) -> Optional[Dict[str, Any]]:
        """移除产物记录（单条或全部），并推送 artifact_removed 事件。

        事件会落入事件日志：刷新/重连重放事件流时，产品列表不会把已删条目复活。
        """

        result = self.store.remove_artifacts(conversation_id, path=path, all_items=all_items)
        if result is None:
            return None
        entry = self.get_or_create(conversation_id)
        if entry is not None:
            removed = [
                str((it or {}).get("path") or "")
                for it in (result.get("removed") or [])
                if isinstance(it, dict)
            ]
            entry.event_bus.push(
                "artifact_removed",
                {
                    "all": bool(all_items),
                    "path": str(path or ""),
                    "paths": [p for p in removed if p],
                },
            )
        return result

    # ---------- 空闲回收 ----------

    def reap_idle(self, now: Optional[float] = None) -> List[str]:
        """保留接口但不再回收任何会话内存实例。

        与 CLI 一致：进程存活期间保持 QueryLoop 与 api_messages 上下文，
        不因空闲超时而丢弃（空实现，始终返回空列表）。
        """

        return []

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
        events = [merged[k] for k in sorted(merged.keys())]
        # 产物事件里可能有历史脏数据（WDClaude 自身源码/运行数据被误记为产物），
        # 回放时按路径过滤掉，避免前端「产物」面板把项目文件当成会话产物。
        return [ev for ev in events if not _is_internal_artifact_event(ev)]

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
                # 推送 answer_ack 并落日志：刷新/重连后前端据此把提问标记为已回答，
                # 否则历史事件重放会把已答问题重新显示成「等待你的回答」
                entry.event_bus.push(
                    "answer_ack",
                    {
                        "request_id": str(request_id or ""),
                        "answer": "" if answer is None else str(answer),
                    },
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
