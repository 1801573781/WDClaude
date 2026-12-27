"""对话记录持久化（JSON）。

一个 Web Conversation 对应一个 JSON 文件，记录：
消息流、产物索引、token 统计、关联的 Engine SessionLog 文件名、project_root。
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import artifact_key, conversations_dir, is_internal_path, safe_id

__all__ = ["ConversationStore", "ConversationMeta"]

_LOCK = threading.RLock()


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _new_id() -> str:
    return uuid.uuid4().hex[:16]


def clean_artifacts(items: Optional[List[Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]:
    """产物列表清洗：剔除 WDClaude 内部文件，同路径只保留一条（保留最后一次记录）。"""

    if not isinstance(items, list):
        return None
    merged: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    passthrough: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if is_internal_path(path):
            continue
        key = artifact_key(path)
        if not key:
            passthrough.append(item)
            continue
        if key in merged:
            merged[key].update(item)
        else:
            merged[key] = dict(item)
            order.append(key)
    result = [merged[k] for k in order]
    result.extend(passthrough)
    return result


@dataclass
class ConversationMeta:
    """会话元数据（不含消息体）。"""

    id: str
    title: str = "新会话"
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    message_count: int = 0
    project_root: str = ""
    engine_sessions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "message_count": self.message_count,
            "project_root": self.project_root,
            "engine_sessions": list(self.engine_sessions),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ConversationMeta":
        return cls(
            id=str(data.get("id") or ""),
            title=str(data.get("title") or "新会话"),
            created_at=str(data.get("created_at") or _now_iso()),
            updated_at=str(data.get("updated_at") or _now_iso()),
            message_count=int(data.get("message_count") or 0),
            project_root=str(data.get("project_root") or ""),
            engine_sessions=list(data.get("engine_sessions") or []),
        )


class ConversationStore:
    """对话记录文件读写（线程安全，原子替换写）。"""

    def __init__(self, root: Optional[Path] = None) -> None:
        self._root = Path(root) if root else conversations_dir()

    @property
    def root(self) -> Path:
        return self._root

    # ---------- 内部路径 ----------

    def _path(self, conversation_id: str) -> Path:
        return self._root / f"{safe_id(conversation_id)}.json"

    def _read(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        path = self._path(conversation_id)
        if not path.exists():
            return None
        try:
            with path.open("r", encoding="utf-8") as fp:
                return json.load(fp)
        except (OSError, ValueError):
            return None

    def _write(self, data: Dict[str, Any]) -> None:
        path = self._path(str(data["id"]))
        tmp = path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        tmp.replace(path)

    # ---------- 会话生命周期 ----------

    def create(self, title: str = "新会话", project_root: str = "") -> Dict[str, Any]:
        """新建对话记录，返回完整记录。"""

        meta = ConversationMeta(id=_new_id(), title=title, project_root=project_root)
        record: Dict[str, Any] = {
            **meta.to_dict(),
            "messages": [],
            "artifacts": [],
            "tokens": {"prompt": 0, "completion": 0, "total": 0},
        }
        with _LOCK:
            self._write(record)
        return record

    def get(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            # 清洗历史脏数据：同路径去重 + 剔除 WDClaude 自身源码/运行数据
            cleaned = clean_artifacts(data.get("artifacts"))
            if cleaned is not None:
                data["artifacts"] = cleaned
            return data

    def list(self) -> List[Dict[str, Any]]:
        """列出全部会话元数据，按更新时间倒序。"""

        items: List[Dict[str, Any]] = []
        with _LOCK:
            if not self._root.exists():
                return items
            for path in self._root.glob("*.json"):
                try:
                    with path.open("r", encoding="utf-8") as fp:
                        data = json.load(fp)
                except (OSError, ValueError):
                    continue
                meta = ConversationMeta.from_dict(data)
                if not meta.id:
                    continue
                # 过滤未产生任何消息的默认空会话（历史遗留 / 误触“新建对话”堆积）
                if meta.message_count <= 0 and meta.title in ("", "新会话"):
                    continue
                items.append(meta.to_dict())
        items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return items

    def delete(self, conversation_id: str) -> bool:
        with _LOCK:
            path = self._path(conversation_id)
            if not path.exists():
                return False
            path.unlink()
            return True

    def rename(self, conversation_id: str, title: str) -> Optional[Dict[str, Any]]:
        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            data["title"] = str(title or "新会话")
            data["updated_at"] = _now_iso()
            self._write(data)
            return data

    # ---------- 消息与产物 ----------

    def append_message(self, conversation_id: str, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """追加一条消息（含 type: user / assistant / system 等）。"""

        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            messages = data.setdefault("messages", [])
            messages.append(message)
            data["message_count"] = len(messages)
            data["updated_at"] = _now_iso()
            self._write(data)
            return data

    def append_artifact(self, conversation_id: str, artifact: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """记录产物；同一路径只保留一条（已存在则原地更新，不追加重复项）。"""

        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            items = data.setdefault("artifacts", [])
            payload = {k: v for k, v in (artifact or {}).items() if k != "updated"}
            key = artifact_key(payload.get("path"))
            if key:
                for existing in items:
                    if isinstance(existing, dict) and artifact_key(existing.get("path")) == key:
                        existing.update(payload)
                        data["updated_at"] = _now_iso()
                        self._write(data)
                        return data
            items.append(payload)
            data["updated_at"] = _now_iso()
            self._write(data)
            return data

    def remove_artifacts(
        self, conversation_id: str, *, path: str = "", all_items: bool = False
    ) -> Optional[Dict[str, Any]]:
        """移除产物记录（all_items=True 清空全部；否则按路径匹配移除）。不删除磁盘文件。"""

        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            items = data.setdefault("artifacts", [])
            if all_items:
                removed = list(items)
                data["artifacts"] = []
            else:
                key = artifact_key(path)
                if not key:
                    return {"removed": [], "count": 0}
                removed = [
                    it for it in items
                    if isinstance(it, dict) and artifact_key(it.get("path")) == key
                ]
                data["artifacts"] = [
                    it for it in items
                    if not (isinstance(it, dict) and artifact_key(it.get("path")) == key)
                ]
            if removed:
                data["updated_at"] = _now_iso()
                self._write(data)
            return {"removed": removed, "count": len(removed)}

    def update_tokens(self, conversation_id: str, delta: Dict[str, int]) -> Optional[Dict[str, Any]]:
        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            tokens = data.setdefault("tokens", {"prompt": 0, "completion": 0, "total": 0})
            for key in ("prompt", "completion", "total"):
                tokens[key] = int(tokens.get(key) or 0) + int(delta.get(key) or 0)
            data["updated_at"] = _now_iso()
            self._write(data)
            return data

    def add_engine_session(self, conversation_id: str, session_file: str) -> None:
        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return
            sessions = data.setdefault("engine_sessions", [])
            if session_file and session_file not in sessions:
                sessions.append(session_file)
                data["updated_at"] = _now_iso()
                self._write(data)

    def set_project_root(self, conversation_id: str, project_root: str) -> Optional[Dict[str, Any]]:
        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            data["project_root"] = str(project_root or "")
            data["updated_at"] = _now_iso()
            self._write(data)
            return data
