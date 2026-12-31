"""同步 WebSocket CDP 客户端（设计稿 2.2 / 9）。

- HTTP GET /json/list 发现 target，再对每个 page target 建 WebSocket
- 同步阻塞读（websocket-client），全程无 asyncio（架构契约）
- 单连接同时只允许一个 in-flight 命令：按 id 匹配响应，顺带收集事件
- 事件缓冲：Page.javascriptDialogOpening 等需要优先返回给模型处理

依赖缺失（websocket-client 未安装）时给出明确安装指引，不静默失败。
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from wdclaude.browser_use import launcher as launcher_mod
from wdclaude.browser_use.launcher import Launcher, probe_cdp


class CDPError(Exception):
    """CDP 层错误（带错误码与人类可读信息）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _require_ws():
    """取 websocket 客户端模块；缺失时抛 CDPError。"""
    try:
        import websocket  # type: ignore
        return websocket
    except Exception as e:
        raise CDPError(
            "missing_dependency",
            "缺少依赖 websocket-client（pip install websocket-client）。"
            f"原始错误: {e}",
        )


class TargetInfo:
    """一个 page target 的元信息。"""

    def __init__(self, raw: Dict[str, Any]):
        self.id = str(raw.get("id", ""))
        self.type = str(raw.get("type", ""))
        self.title = str(raw.get("title", ""))
        self.url = str(raw.get("url", ""))
        self.ws_url = str(raw.get("webSocketDebuggerUrl", ""))


class CDPConnection:
    """单个 target 的同步 CDP 连接。"""

    def __init__(self, ws_url: str, timeout: float = 20.0,
                 on_event: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.ws_url = ws_url
        self.timeout = float(timeout or 20.0)
        self._on_event = on_event
        self._ws = None
        self._next_id = 0
        self._lock = threading.RLock()
        self._events: List[Dict[str, Any]] = []
        self._closed = False


    # ---------------- 连接 ----------------
    def connect(self) -> None:
        websocket = _require_ws()
        try:
            self._ws = websocket.create_connection(
                self.ws_url, timeout=max(2.0, self.timeout),
                suppress_origin=True,
            )
        except Exception as e:
            raise CDPError("connect_failed", f"连接 CDP 失败: {e}")
        self._closed = False


    @property
    def connected(self) -> bool:
        return bool(self._ws) and not self._closed


    def close(self) -> None:
        self._closed = True
        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


    # ---------------- 发送/接收 ----------------
    def send(self, method: str, params: Optional[Dict[str, Any]] = None) -> int:
        """发一条命令（不等响应），返回 message id。"""
        if not self.connected:
            raise CDPError("not_connected", "CDP 连接已断开，请重新连接")
        self._next_id += 1
        mid = self._next_id
        payload = {"id": mid, "method": method, "params": params or {}}
        try:
            self._ws.send(json.dumps(payload, ensure_ascii=False))
        except Exception as e:
            self._closed = True
            raise CDPError("send_failed", f"发送 CDP 命令失败: {e}")
        return mid


    def wait_response(self, mid: int, timeout: Optional[float] = None) -> Dict[str, Any]:
        """等待指定 id 的响应，期间收集事件。"""
        t0 = time.time()
        deadline = t0 + float(timeout or self.timeout)
        while True:
            if time.time() > deadline:
                raise CDPError("timeout", f"等待 CDP 响应超时（id={mid}, {timeout or self.timeout}s）")
            try:
                raw = self._ws.recv()
            except Exception as e:
                self._closed = True
                raise CDPError("recv_failed", f"读取 CDP 消息失败: {e}")
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if "id" in msg and int(msg.get("id", -1)) == int(mid):
                if "error" in msg:
                    err = msg.get("error") or {}
                    raise CDPError("protocol_error",
                                   f"CDP 错误 {err.get('code')}: {err.get('message')}")
                return msg.get("result") or {}
            if "method" in msg:
                self._on_event and self._on_event(msg)
                self._events.append(msg)


    def call(self, method: str, params: Optional[Dict[str, Any]] = None,
             timeout: Optional[float] = None) -> Dict[str, Any]:
        """同步调用一条 CDP 命令。"""
        with self._lock:
            mid = self.send(method, params)
            return self.wait_response(mid, timeout)


    def drain_events(self) -> List[Dict[str, Any]]:
        """取走已收集的事件（非阻塞，仅返回此前 call 期间缓存的）。"""
        out = list(self._events)
        self._events.clear()
        return out


    def pump_once(self, timeout: float = 0.2) -> Optional[Dict[str, Any]]:
        """非阻塞取一条消息（事件或响应），用于轮询等待条件。"""
        if not self.connected:
            return None
        with self._lock:
            try:
                self._ws.settimeout(timeout)
                raw = self._ws.recv()
            except Exception:
                try:
                    self._ws.settimeout(max(2.0, self.timeout))
                except Exception:
                    pass
                return None
            try:
                self._ws.settimeout(max(2.0, self.timeout))
            except Exception:
                pass
        if not raw:
            return None
        try:
            msg = json.loads(raw)
        except Exception:
            return None
        if "method" in msg:
            self._on_event and self._on_event(msg)
            self._events.append(msg)
        return msg


class CDPEngine:
    """CDP 引擎：target 发现、连接缓存、版本信息。"""

    def __init__(self, launcher: Launcher, timeout: float = 20.0):
        self.launcher = launcher
        self.timeout = float(timeout or 20.0)
        self._conns: Dict[str, CDPConnection] = {}
        self._events: List[Dict[str, Any]] = []
        self._lock = threading.RLock()
        self._version: Optional[str] = None


    # ---------------- 连接管理 ----------------
    def ensure_ready(self) -> Tuple[bool, str]:
        """确保 CDP 可用（必要时启动浏览器）。"""
        ok, msg = self.launcher.ensure_connected()
        if not ok:
            return False, msg
        return True, ""


    def version_info(self) -> Dict[str, Any]:
        """取 http://host:port/json/version。"""
        info = self.launcher._port and probe_cdp(
            self.launcher.host, self.launcher._port, 2.0) or {}
        self._version = str(info.get("Browser", "") or "") or self._version
        return info or {}


    def list_targets(self, types: Tuple[str, ...] = ("page",)) -> List[TargetInfo]:
        """列出 target（默认只取 page）。"""
        if not self.launcher.port:
            return []
        data = launcher_mod.http_get_json(
            f"{self.launcher.cdp_base()}/json/list",
            timeout=min(5.0, self.timeout),
        )
        if not data or not isinstance(data, list):
            return []
        out: List[TargetInfo] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            ti = TargetInfo(item)
            if ti.type and types and ti.type not in types:
                continue
            if not ti.ws_url:
                continue
            out.append(ti)
        return out


    def connection_for(self, target: TargetInfo) -> CDPConnection:
        """取（或建）某个 target 的连接。"""
        with self._lock:
            conn = self._conns.get(target.id)
            if conn is not None and conn.connected and conn.ws_url == target.ws_url:
                return conn
            if conn is not None:
                conn.close()
            conn = CDPConnection(target.ws_url, timeout=self.timeout,
                                 on_event=self._on_event)
            conn.connect()
            self._conns[target.id] = conn
            return conn


    def get_connection(self, target_id: str) -> Optional[CDPConnection]:
        with self._lock:
            return self._conns.get(target_id)


    def _on_event(self, msg: Dict[str, Any]) -> None:
        self._events.append(msg)


    def reset(self) -> None:
        """断连后清缓存（ref 表由 provider 清理）。"""
        with self._lock:
            for c in self._conns.values():
                try:
                    c.close()
                except Exception:
                    pass
            self._conns.clear()
            self._events.clear()
        self._version = None


    def close_target(self, target_id: str) -> None:
        with self._lock:
            c = self._conns.pop(target_id, None)
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass


    def shutdown(self, force: bool = False) -> None:
        self.reset()
        self.launcher.shutdown(force=force)


    # ---------------- 高风险动作（无 target 连接） ----------------
    def create_page(self, url: str = "about:blank") -> str:
        """用 /json/new 建新 tab，返回 target id。"""
        import urllib.request
        endpoint = f"{self.launcher.cdp_base()}/json/new?{url}"
        try:
            req = urllib.request.Request(endpoint, method="PUT")
            with urllib.request.urlopen(req, timeout=min(5.0, self.timeout)) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return str(data.get("id", ""))
        except Exception:
            pass
        try:
            with urllib.request.urlopen(endpoint, timeout=min(5.0, self.timeout)) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return str(data.get("id", ""))
        except Exception as e:
            raise CDPError("tab_new_failed", f"新建 tab 失败: {e}")


    def activate_target(self, target_id: str) -> None:
        """把某 tab 置前（/json/activate/{id}）。"""
        import urllib.request
        endpoint = f"{self.launcher.cdp_base()}/json/activate/{target_id}"
        try:
            with urllib.request.urlopen(endpoint, timeout=min(3.0, self.timeout)):
                pass
        except Exception:
            pass


    def close_page(self, target_id: str) -> None:
        """关闭某 tab（/json/close/{id}）。"""
        import urllib.request
        endpoint = f"{self.launcher.cdp_base()}/json/close/{target_id}"
        try:
            with urllib.request.urlopen(endpoint, timeout=min(3.0, self.timeout)):
                pass
        except Exception:
            pass
        self.close_target(target_id)


    def drain_dialogs(self) -> List[Dict[str, Any]]:
        """取走已缓冲的 JS 对话框事件。"""
        out: List[Dict[str, Any]] = []
        with self._lock:
            for ev in self._events:
                if ev.get("method") == "Page.javascriptDialogOpening":
                    out.append(ev)
            self._events = [ev for ev in self._events
                            if ev.get("method") != "Page.javascriptDialogOpening"]
        return out
