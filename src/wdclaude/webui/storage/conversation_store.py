"""对话记录持久化（JSON）。

一个 Web Conversation 对应一个 JSON 文件，记录：
消息流、产物索引、token 统计、关联的 Engine SessionLog 文件名、project_root。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import artifact_key, conversations_dir, is_internal_path, safe_id

__all__ = ["ConversationStore", "ConversationMeta"]

_LOCK = threading.RLock()

# 绝对路径（Windows 盘符 / 类 Unix）的单个 token，用于从标题里剔除附件路径
# 注意：只把「纯 ASCII 路径」视为路径 token；像 "D:/xxx.md，生成代码" 这种
# 中文紧跟路径的整句不是附件路径，不能被剔除，否则标题会只剩几个字。
_PATH_TOKEN_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|/|~[\\/])[\x21-\x7e]*$")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _strip_path_tokens(text: str) -> str:
    """去掉输入里的纯路径 token（上传附件的绝对路径），只留真正的文字。"""

    kept_lines: List[str] = []
    for line in str(text or "").splitlines():
        tokens = [tok for tok in line.split() if not _PATH_TOKEN_RE.match(tok)]
        if tokens:
            kept_lines.append(" ".join(tokens))
    return " ".join(kept_lines).strip()


# 内嵌在文本中的绝对路径（路径本身只含 ASCII 可见字符；可紧贴中文，无空格）
_EMBEDDED_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|(?<![\w.])/|~[\\/])[\x21-\x7e]*")


def _shorten_paths(token: str) -> str:
    """把 token 中内嵌的绝对路径替换为文件名（只保留可读部分）。"""

    def _repl(match: "re.Match[str]") -> str:
        raw = match.group(0)
        base = os.path.basename(raw.replace("\\", "/").rstrip("/"))
        return base or raw

    return _EMBEDDED_PATH_RE.sub(_repl, token)


def derive_title(messages: Optional[List[Dict[str, Any]]], limit: int = 30) -> str:
    """从消息列表推导会话标题：取最早一条用户输入（空白折叠后截断）。

    跳过 AskUserQuestion 的 answer 消息（type=answer）、斜杠命令记录（type=command），
    以及「只有附件路径、没有文字」的输入（上传视频/图片时前端会拼上文件路径），
    向后找第一条真正带文字的输入。该标题是 LLM 总结失败时的兜底文案。
    """

    full = derive_full_title(messages)
    if not full:
        return ""
    tokens = [tok for tok in full.split() if tok]
    if tokens and all(_PATH_TOKEN_RE.match(tok) for tok in tokens):
        # 纯附件路径输入：标题只留文件名（整条路径又长又没信息量），
        # 完整路径仍保留在 full_title 的悬停提示里
        return (_shorten_paths(full) or full)[:limit]
    if full.startswith("/"):
        # 斜杠命令：原样展示，不把 "/mem" 当路径截成 "mem"
        return full[:limit]
    # 文字 + 路径混排（如「请按照 D:/a/b/spec.md，生成代码」）：把 token 里内嵌的
    # 绝对路径（含与中文粘连、无空格的情形）替换成文件名，避免标题被长目录占满。
    display = " ".join(_shorten_paths(tok) for tok in tokens).strip()
    return (display or full)[:limit]


def derive_full_title(messages: Optional[List[Dict[str, Any]]]) -> str:
    """最早一条用户输入的完整信息（不截断，供悬停 tooltip 显示）。"""

    for message in messages or []:
        if not isinstance(message, dict):
            continue
        # 跳过提问选项回复与斜杠命令记录（命令不是会话主题，不参与标题推导）
        if message.get("role") != "user" or message.get("type") in ("answer", "command"):
            continue
        raw = str(message.get("content") or "").strip()
        if not raw:
            continue
        if raw.startswith("/"):
            # 斜杠命令：原样作为标题，不能把 "/mem" 当绝对路径 token 剔除只剩 "show"
            return " ".join(raw.split())
        stripped = _strip_path_tokens(raw)
        if stripped:
            collapsed = " ".join(stripped.split())
            if collapsed:
                return collapsed
        else:
            # 纯附件路径输入：完整路径本身就是这条用户输入的信息
            collapsed = " ".join(raw.split())
            if collapsed:
                return collapsed
    return ""


def is_attachment_path_title(title: str) -> bool:
    """标题是否只是一个附件绝对路径（没有任何文字）。

    历史版本让标题跟随「最新一条输入」，纯附件（录屏/图片）消息会把整条路径写进
    标题；这类标题对人没有信息量，读取时按「最早一条用户输入」重新推导。
    """

    tokens = [tok for tok in str(title or "").split() if tok]
    return bool(tokens) and all(_PATH_TOKEN_RE.match(tok) for tok in tokens)


def needs_derived_title(title: str) -> bool:
    """标题是否缺失/默认/只是附件路径（需要按最早一条用户输入推导兜底标题）。"""

    text = str(title or "").strip()
    return not text or text == "新会话" or is_attachment_path_title(text)


def needs_summary_title(source: str) -> bool:
    """标题是否还需要让大模型总结一次。

    标题只有在两种情况下视为已定稿，不再让 LLM 改动：
    - source="llm"：已由大模型总结生成；
    - source="user"：用户手动重命名。
    历史数据没有 source 标记（标题是旧版本直接把原文抄过来的），需要重新总结。
    """

    return str(source or "").strip().lower() not in ("llm", "user")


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


def earliest_message_time(messages: Optional[List[Dict[str, Any]]]) -> str:
    """会话最早一条消息的时间戳（没有消息时返回空串）。"""

    for message in messages or []:
        if not isinstance(message, dict):
            continue
        ts = str(message.get("ts") or "").strip()
        if ts:
            return ts
    return ""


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
    full_title: str = ""
    started_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "full_title": self.full_title or self.title,
            "created_at": self.created_at,
            "started_at": self.started_at or self.created_at,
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
            started_at=str(data.get("started_at") or ""),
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
            # 标题只在缺失/默认态/附件路径时回退为「最早一条用户输入」派生的兜底标题；
            # 已有标题（LLM 总结生成 / 用户重命名）一律保留，不再被新的输入覆盖
            if needs_derived_title(data.get("title")):
                derived = derive_title(data.get("messages"))
                if derived:
                    data["title"] = derived
                    full = derive_full_title(data.get("messages"))
                    data["full_title"] = full or derived
            # 会话开始时间＝最早一条消息的时间（列表展示用；没有消息时退回创建时间）
            data["started_at"] = earliest_message_time(data.get("messages")) or str(
                data.get("created_at") or ""
            )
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
                # 缺失标题/只是附件路径时回退到「最早一条用户输入」的派生标题；
                # 已有标题（LLM 总结 / 用户重命名）保留，不随新输入改动
                if needs_derived_title(meta.title):
                    derived = derive_title(data.get("messages"))
                    if derived:
                        meta.title = derived
                        meta.full_title = derive_full_title(data.get("messages")) or derived
                # 会话开始时间＝最早一条消息的时间（没有消息时退回创建时间）
                meta.started_at = earliest_message_time(data.get("messages")) or meta.created_at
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
            data["full_title"] = data["title"]
            data["title_source"] = "user"
            data["updated_at"] = _now_iso()
            self._write(data)
            return data

    def stored_title(self, conversation_id: str) -> str:
        """读取磁盘上保存的标题原值（不做派生兜底），供判定是否需要生成标题。"""

        with _LOCK:
            data = self._read(conversation_id)
            return str((data or {}).get("title") or "").strip()

    def title_source(self, conversation_id: str) -> str:
        """标题来源：llm（大模型总结）/ user（用户重命名）/ 空（历史原文抄录）。"""

        with _LOCK:
            data = self._read(conversation_id) or {}
            return str(data.get("title_source") or "").strip()

    def set_title(
        self, conversation_id: str, title: str, full_title: str = ""
    ) -> Optional[Dict[str, Any]]:
        """写入生成/总结得到的会话标题（full_title 为完整原文，供悬停提示）。"""

        text = str(title or "").strip()
        if not text:
            return None
        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            data["title"] = text
            data["full_title"] = str(full_title or text).strip() or text
            data["title_source"] = "llm"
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
            # 仅在标题缺失/默认态时回退为「最早一条用户输入」的派生标题；
            # 已有标题（LLM 总结生成 / 用户重命名）不再被新的用户输入覆盖
            if (
                isinstance(message, dict)
                and message.get("role") == "user"
                and message.get("type") not in ("answer", "command")
                and needs_derived_title(data.get("title"))
            ):
                derived = derive_title(messages)
                if derived:
                    data["title"] = derived
                    data["full_title"] = derive_full_title(messages) or derived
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

    def output_dir(self, conversation_id: str) -> str:
        """读取该会话的产出目录（尚未分配时返回空串）。"""

        with _LOCK:
            data = self._read(conversation_id) or {}
            return str(data.get("output_dir") or "")

    def set_output_dir(self, conversation_id: str, output_dir: str) -> Optional[Dict[str, Any]]:
        """记录该会话的产出目录（两级子目录：<用户名>/<首次绘画时间>）。"""

        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            data["output_dir"] = str(output_dir or "")
            self._write(data)
            return data

    def set_project_root(self, conversation_id: str, project_root: str) -> Optional[Dict[str, Any]]:
        with _LOCK:
            data = self._read(conversation_id)
            if data is None:
                return None
            data["project_root"] = str(project_root or "")
            data["updated_at"] = _now_iso()
            self._write(data)
            return data
