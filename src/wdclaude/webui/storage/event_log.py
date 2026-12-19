"""事件历史追加日志（JSONL）。

用于 WebSocket 断线重连后的 ``after_seq`` 补齐与页面刷新恢复。
每条事件一行 JSON，seq 严格递增。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import events_dir, safe_id

__all__ = ["EventLog"]

_LOCK = threading.RLock()


class EventLog:
    """按会话追加事件日志，支持按 seq 拉取。"""

    def __init__(self, root: Optional[Path] = None) -> None:
        self._root = Path(root) if root else events_dir()

    def _path(self, conversation_id: str) -> Path:
        return self._root / f"{safe_id(conversation_id)}.log"

    def append(self, conversation_id: str, event: Dict[str, Any]) -> None:
        """追加一条事件到日志文件。"""

        path = self._path(conversation_id)
        with _LOCK:
            try:
                with path.open("a", encoding="utf-8") as fp:
                    fp.write(json.dumps(event, ensure_ascii=False) + "\n")
            except OSError:
                pass

    def read(self, conversation_id: str, after_seq: int = 0) -> List[Dict[str, Any]]:
        """读取 seq 大于 after_seq 的事件列表。"""

        path = self._path(conversation_id)
        if not path.exists():
            return []
        events: List[Dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8") as fp:
                for line in fp:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if int(event.get("seq") or 0) > after_seq:
                        events.append(event)
        except OSError:
            return []
        events.sort(key=lambda e: int(e.get("seq") or 0))
        return events

    def last_seq(self, conversation_id: str) -> int:
        """返回日志中最大的 seq（无日志返回 0）。"""

        events = self.read(conversation_id, after_seq=0)
        if not events:
            return 0
        return int(events[-1].get("seq") or 0)

    def clear(self, conversation_id: str) -> None:
        """删除该会话的事件日志。"""

        path = self._path(conversation_id)
        with _LOCK:
            if path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass
