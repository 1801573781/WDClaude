"""替身辅助进程（Stub Helper）。

用途（设计稿 7.7 测试隔离）：CI 在无 Windows 桌面的环境里跑协议与预算测试。
上游可用它回放「录制好的观测序列」，也可用内置默认数据探索流程。

能力位与真实辅助进程保持一致（list_windows / observe / mode_action / ...），
行为完全由内存数据驱动，绝不触碰任何系统 API。
"""

from __future__ import annotations

import base64
import hashlib
import time
from typing import Any, Dict, List, Optional

# 1x1 透明 PNG 的 data URL（默认占位截图，避免依赖 Pillow）
_TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8AAAwAB/AGt"
    "SAAAAABJRU5ErkJggg=="
)


def _default_window() -> Dict[str, Any]:
    return {
        "window_id": 1024,
        "title": "示例应用 - 未命名",
        "process": "stub.exe",
        "exe": "C:/stub/stub.exe",
        "pid": 4321,
        "class_name": "StubClass",
        "rect": [100, 100, 800, 600],
        "elevated": False,
        "foreground": True,
    }


def _default_tree() -> List[Dict[str, Any]]:
    return [
        {
            "node_id": "w1", "role": "Window", "name": "示例应用 - 未命名",
            "patterns": [], "bounds": [100, 100, 800, 600],
            "enabled": True, "visible": True,
            "children": [
                {
                    "node_id": "m1", "role": "MenuBarControl", "name": "",
                    "patterns": ["invoke"], "bounds": [100, 100, 800, 24],
                    "enabled": True, "visible": True,
                    "children": [
                        {
                            "node_id": "m1_1", "role": "MenuItemControl", "name": "文件",
                            "patterns": ["invoke"], "bounds": [104, 104, 60, 20],
                            "enabled": True, "visible": True, "children": [],
                        }
                    ],
                },
                {
                    "node_id": "e1", "role": "EditControl", "name": "文本编辑器",
                    "patterns": ["value"], "bounds": [112, 140, 780, 520],
                    "enabled": True, "visible": True, "children": [],
                    "value": "hello world",
                },
                {
                    "node_id": "b1", "role": "ButtonControl", "name": "保存",
                    "patterns": ["invoke"], "bounds": [820, 140, 60, 28],
                    "enabled": True, "visible": True, "children": [],
                },
            ],
        }
    ]


class StubHelper:
    """替身辅助进程：方法名即 IPC method（由 HelperClient 反射调用）。"""

    version = "stub-1"

    def __init__(self, recordings: Optional[List[Dict[str, Any]]] = None):
        self._recordings = list(recordings or [])
        self._cursor = 0
        self._windows: List[Dict[str, Any]] = [_default_window()]
        self._trees: Dict[int, List[Dict[str, Any]]] = {1024: _default_tree()}
        self._values: Dict[str, Any] = {"e1": "hello world"}
        self._modal: List[Dict[str, Any]] = []
        self._elevated = False
        self._locked = False
        self._secure_desktop = False
        self._shutdown = False
        self.action_log: List[Dict[str, Any]] = []

    # ---------------- 能力 ----------------
    def capabilities(self) -> List[str]:
        return [
            "list_windows", "observe", "query_elements", "wait_for",
            "mode_action", "input_action", "window_action", "launch_app",
            "security_probe", "screenshot",
        ]

    # ---------------- 协议方法 ----------------
    def handshake(self, **kwargs) -> Dict[str, Any]:
        return {
            "protocol": "1",
            "helper_version": self.version,
            "capabilities": self.capabilities(),
            "platform": "stub",
            "dpi_aware": True,
        }

    def list_windows(self, include_hidden: bool = False, **kwargs) -> Dict[str, Any]:
        windows = list(self._windows)
        if not include_hidden:
            windows = [w for w in windows if w.get("visible", True)]
        return {"windows": windows}

    def observe(self, window_id: int = 1024, include_tree: bool = True,
                include_screenshot: bool = True, **kwargs) -> Dict[str, Any]:
        win = next((w for w in self._windows if int(w["window_id"]) == int(window_id)), None)
        if win is None:
            raise ValueError(f"窗口不存在: {window_id}")
        # 回放录制序列（若有）
        if self._recordings and self._cursor < len(self._recordings):
            frame = dict(self._recordings[self._cursor])
            self._cursor += 1
            return frame

        w = dict(win)
        w["foreground"] = True
        return {
            "window": w,
            "tree": self._trees.get(int(window_id), []) if include_tree else [],
            "screenshot": {
                "data_url": "data:image/png;base64," + _TINY_PNG_B64,
                "width": w["rect"][2], "height": w["rect"][3], "long_edge": max(w["rect"][2], w["rect"][3]),
            } if include_screenshot else None,
            "modal_windows": list(self._modal),
            "tree_degraded": False,
            "timestamp": time.time(),
        }

    def query_elements(self, window_id: int = 1024, role: str = "",
                       name_pattern: str = "", limit: int = 20, **kwargs) -> Dict[str, Any]:
        tree = self._trees.get(int(window_id), [])
        out: List[Dict[str, Any]] = []

        def walk(nodes):
            for n in nodes:
                if len(out) >= int(limit):
                    return
                if role and str(n.get("role", "")).lower() != role.lower():
                    walk(n.get("children") or [])
                    continue
                if name_pattern and name_pattern.lower() not in str(n.get("name", "")).lower():
                    walk(n.get("children") or [])
                    continue
                out.append(n)
                walk(n.get("children") or [])

        walk(tree)
        return {"nodes": out}

    def wait_for(self, window_id: int = 1024, condition: Optional[Dict[str, Any]] = None,
                 timeout_ms: int = 3000, **kwargs) -> Dict[str, Any]:
        return {
            "satisfied": True,
            "elapsed_ms": 10,
            "snapshot_hash": hashlib.md5(
                f"{window_id}:{condition}".encode("utf-8")).hexdigest(),
        }

    def mode_action(self, window_id: int = 1024, ref: str = "", action: str = "",
                    value: str = "", direction: str = "", amount: int = 1,
                    settle_timeout_ms: int = 1000, **kwargs) -> Dict[str, Any]:
        self.action_log.append({"method": "mode_action", "ref": ref, "action": action,
                                "value": value})
        effect: Dict[str, Any] = {"changed": True}
        if action == "value":
            self._values[ref] = value
            effect["value"] = value
        elif action in ("toggle",):
            effect["toggled"] = True
        elif action in ("select",):
            effect["selected"] = True
        elif action in ("scroll",):
            effect["offsets"] = {"direction": direction, "amount": amount}
        return {
            "effect": effect,
            "stability": "stable",
            "snapshot_hash": hashlib.md5(
                f"{window_id}:{ref}:{action}:{value}".encode("utf-8")).hexdigest(),
            "modal_windows": list(self._modal),
        }

    def input_action(self, window_id: int = 1024, action: str = "click",
                     x: int = 0, y: int = 0, text: str = "",
                     keys: Optional[List[str]] = None, **kwargs) -> Dict[str, Any]:
        self.action_log.append({"method": "input_action", "action": action,
                                "x": x, "y": y, "text": text, "keys": keys})
        return {
            "effect": {"changed": True, "action": action},
            "stability": "stable",
            "snapshot_hash": hashlib.md5(
                f"{window_id}:{action}:{x}:{y}:{text}".encode("utf-8")).hexdigest(),
            "occluded": False,
        }

    def window_action(self, window_id: int = 1024, action: str = "activate",
                      x: int = 0, y: int = 0, width: int = 0, height: int = 0,
                      **kwargs) -> Dict[str, Any]:
        win = next((w for w in self._windows if int(w["window_id"]) == int(window_id)), None)
        rect = list(win["rect"]) if win else [0, 0, 0, 0]
        if action == "move_resize" and win:
            rect = [x, y, width or rect[2], height or rect[3]]
            win["rect"] = rect
        return {"rect": rect, "foreground": True}

    def launch_app(self, exe: str = "", args: Optional[List[str]] = None,
                   **kwargs) -> Dict[str, Any]:
        new_id = max([int(w["window_id"]) for w in self._windows] + [1024]) + 1
        self._windows.append({
            "window_id": new_id,
            "title": f"{exe} - 新窗口",
            "process": str(exe).rsplit("/", 1)[-1],
            "exe": exe, "pid": new_id,
            "class_name": "StubClass", "rect": [0, 0, 640, 480],
            "elevated": False, "foreground": True,
        })
        return {"pid": new_id, "window_id": new_id}

    def security_probe(self, window_id: int = 1024, **kwargs) -> Dict[str, Any]:
        return {
            "elevated": self._elevated,
            "locked": self._locked,
            "secure_desktop": self._secure_desktop,
            "integrity_level": "medium",
        }

    def shutdown(self, **kwargs) -> Dict[str, Any]:
        self._shutdown = True
        return {"bye": True}
