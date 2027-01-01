"""技能运行态存储：启用/置顶/使用次数，原子写入 JSON（线程安全）。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict

from .models import SkillState

_STATE_VERSION = 1


class SkillStateStore:
    """skills_state.json 读写（与技能文件内容分离）。"""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> Dict[str, SkillState]:
        if not self._path.is_file():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        items = data.get("skills") if isinstance(data, dict) else None
        result: Dict[str, SkillState] = {}
        if isinstance(items, dict):
            for name, raw in items.items():
                result[str(name)] = SkillState.from_dict(raw if isinstance(raw, dict) else {})
        return result

    def _save(self, items: Dict[str, SkillState]) -> None:
        payload = {
            "version": _STATE_VERSION,
            "skills": {name: state.to_dict() for name, state in items.items()},
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except OSError:
            # 状态写入失败不阻断技能页操作（下次仍按默认态处理）
            pass

    def get(self, name: str) -> SkillState:
        with self._lock:
            return self._load().get(str(name or ""), SkillState())

    def get_all(self) -> Dict[str, SkillState]:
        with self._lock:
            return self._load()

    def update(self, name: str, enabled: Any = None, pinned: Any = None) -> SkillState:
        key = str(name or "")
        with self._lock:
            items = self._load()
            state = items.get(key, SkillState())
            if enabled is not None:
                state.enabled = bool(enabled)
            if pinned is not None:
                state.pinned = bool(pinned)
            items[key] = state
            self._save(items)
            return state

    def record_use(self, name: str) -> SkillState:
        key = str(name or "")
        with self._lock:
            items = self._load()
            state = items.get(key, SkillState())
            state.usage_count = max(0, int(state.usage_count)) + 1
            state.last_used_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            items[key] = state
            self._save(items)
            return state

    def remove(self, name: str) -> None:
        key = str(name or "")
        with self._lock:
            items = self._load()
            if key in items:
                items.pop(key, None)
                self._save(items)
