"""用户目录配置存储：编码项目目录（code_project） + 工作区（workspace）。

按 username 维度持久化在 B/.wdclaude/config/users.json::

    {"adm": {"code_project": "D:/AI/WDClaude", "workspace": "D:/AI/work"}}

- 默认用户名为 adm，默认口令沿用 Web UI 既有口令（webui.yaml 哈希）。
- 未配置 code_project / workspace 的用户视为「未就绪」，后端拒绝其业务请求。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from wdclaude.paths import paths

__all__ = ["DEFAULT_USERNAME", "DirSettingsStore", "settings_store"]

DEFAULT_USERNAME = "adm"
_FIELDS = ("code_project", "workspace")


class DirSettingsStore:
    """按 username 读写目录配置（线程安全，JSON 文件持久化）。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = Path(path) if path else (paths.b_config_dir / "users.json")
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> Dict[str, Any]:
        if not self._path.is_file():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: Dict[str, Any]) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except OSError:
            pass

    @staticmethod
    def _name(username: Any) -> str:
        name = str(username or "").strip()
        return name or DEFAULT_USERNAME

    def get(self, username: Any = DEFAULT_USERNAME) -> Dict[str, Any]:
        """返回该用户的目录配置（缺省为空串）。"""

        name = self._name(username)
        with self._lock:
            item = self._load().get(name) or {}
        result: Dict[str, Any] = {"username": name}
        for field in _FIELDS:
            result[field] = str(item.get(field) or "")
        return result

    def save(
        self,
        username: Any = DEFAULT_USERNAME,
        code_project: Optional[str] = None,
        workspace: Optional[str] = None,
    ) -> Dict[str, Any]:
        """保存（或修改）该用户的目录配置，未传入的字段保持不变。"""

        name = self._name(username)
        with self._lock:
            data = self._load()
            item = data.get(name)
            if not isinstance(item, dict):
                item = {}
            if code_project is not None:
                item["code_project"] = str(code_project).strip()
            if workspace is not None:
                item["workspace"] = str(workspace).strip()
            data[name] = item
            self._save(data)
        return self.get(name)

    def remove(self, username: Any = DEFAULT_USERNAME, field: str = "") -> Dict[str, Any]:
        """删除单个字段（field=code_project/workspace）或全部配置。"""

        name = self._name(username)
        with self._lock:
            data = self._load()
            item = data.get(name)
            if isinstance(item, dict):
                if field in _FIELDS:
                    item.pop(field, None)
                    data[name] = item
                else:
                    data.pop(name, None)
                self._save(data)
        return self.get(name)

    def is_ready(self, username: Any = DEFAULT_USERNAME) -> bool:
        """code_project 与 workspace 均已设置才算就绪。"""

        conf = self.get(username)
        return bool(conf["code_project"] and conf["workspace"])


settings_store = DirSettingsStore()
