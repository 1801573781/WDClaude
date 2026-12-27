"""传输层：辅助进程客户端（Computer Use，设计稿第二章 L2 + 附录 A）。

职责：
- 启动/监管辅助进程（懒启动）
- 握手与能力查询（capability 功能位）
- 按行 JSON 收发（stdout 专供协议，日志走 stderr）
- 请求-响应关联（id 匹配）、超时、取消、崩溃重连
- 看门狗：超时无响应强杀并重启，会话状态作废（ref 表由上层清空）

平台约束：Windows 原生交互进程（非服务）；非 Windows 平台不启动，
直接返回 capability_missing 诊断文本（不影响 WDClaude 其余功能）。
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

# 协议版本
PROTOCOL_VERSION = "1"

# 默认超时（秒）
DEFAULT_REQUEST_TIMEOUT = 20.0
DEFAULT_HANDSHAKE_TIMEOUT = 30.0
DEFAULT_WATCHDOG_INTERVAL = 5.0

# 错误码（与设计稿附录 B 对齐）
ERR_TIMEOUT = "timeout"
ERR_HELPER_UNAVAILABLE = "helper_unavailable"
ERR_HELPER_CRASHED = "helper_crashed"
ERR_CAPABILITY_MISSING = "capability_missing"
ERR_INTERNAL = "internal_error"
ERR_PROTOCOL = "protocol_error"


class HelperError(Exception):
    """辅助进程调用失败（携带结构化错误码）。"""


    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


@dataclass
class HelperConfig:
    """辅助进程启动配置（来自 config.yaml computer_use 段）。"""

    helper_path: str = ""            # 辅助进程脚本绝对路径（空则用内置默认入口）
    helper_args: List[str] = None    # 额外命令行参数
    python_executable: str = ""      # 解释器（空则用当前 sys.executable）
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT
    handshake_timeout: float = DEFAULT_HANDSHAKE_TIMEOUT
    auto_restart: bool = True
    max_restarts: int = 3
    enabled: bool = True


class HelperClient:
    """辅助进程客户端（真辅助进程 + 内置替身两种后端）。

    通信模型：
    - 写线程：把请求按行写入子进程 stdin
    - 读线程：按行读 stdout，按 id 唤醒等待者（或记录事件）
    - 看门狗：请求超时/无响应 → 强杀子进程并置位需重连

    无进程模式（in-process）：当 helper_path 指向 None 或 replaceable=True 时，
    直接用替身实现（用于 CI 回归，无 Windows 桌面环境也能跑协议测试）。
    """


    def __init__(self, config: Optional[HelperConfig] = None,
                 in_process_helper: Any = None):
        self.config = config or HelperConfig()
        self._in_process = in_process_helper  # 替身（回放/模拟）实现
        self._proc: Optional[subprocess.Popen] = None
        self._stdout_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._reader_alive = False
        self._lock = threading.RLock()
        self._pending: Dict[int, "queue.Queue[Dict[str, Any]]"] = {}
        self._events: List[Dict[str, Any]] = []
        self._events_lock = threading.Lock()
        self._seq = 0
        self._restarts = 0
        self._started_at = 0.0
        self._handshake_info: Dict[str, Any] = {}
        self._capabilities: List[str] = []
        self._last_error: str = ""
        self._eof_flag = threading.Event()

    # ---------------- 生命周期 ----------------
    def is_platform_supported(self) -> bool:
        """当前平台是否支持辅助进程（仅 Windows 原生）。"""
        return sys.platform.startswith("win")

    def is_running(self) -> bool:
        """辅助进程是否存活（in-process 替身恒为 True）。"""
        if self._in_process is not None:
            return True
        return self._proc is not None and self._proc.poll() is None

    def ensure_started(self) -> Dict[str, Any]:
        """懒启动 + 握手。返回握手信息；失败抛 HelperError。"""
        if self._in_process is not None:
            return self._inproc_handshake()

        if not self.is_platform_supported():
            raise HelperError(
                ERR_CAPABILITY_MISSING,
                "Computer Use 辅助进程仅支持 Windows 原生桌面环境"
                f"（当前平台: {sys.platform}）；非 Windows / WSL 下不可用。",
            )

        if self.is_running():
            return self._handshake_info

        return self._start_and_handshake()


    def _inproc_handshake(self) -> Dict[str, Any]:
        """替身后端的握手（替身自带 capabilities）。"""
        helper = self._in_process
        caps: List[str] = []
        if hasattr(helper, "capabilities"):
            try:
                caps = list(helper.capabilities() or [])
            except Exception:
                caps = []
        info = {
            "protocol": PROTOCOL_VERSION,
            "helper_version": getattr(helper, "version", "stub-1"),
            "capabilities": caps,
            "platform": sys.platform,
            "dpi_aware": True,
            "stub": True,
        }
        self._handshake_info = info
        self._capabilities = caps
        return info


    def _helper_command(self) -> List[str]:
        """组装子进程命令行。"""
        cfg = self.config
        python_exe = cfg.python_executable or sys.executable or "python"
        if cfg.helper_path:
            entry = str(Path(cfg.helper_path))
        else:
            # 内置默认入口：本包 helper/main.py
            entry = str(Path(__file__).resolve().parent / "helper" / "main.py")
        cmd = [python_exe, "-u", entry]
        if cfg.helper_args:
            cmd.extend([str(a) for a in cfg.helper_args])
        return cmd


    def _start_and_handshake(self) -> Dict[str, Any]:
        with self._lock:
            self._start_process_locked()
        try:
            resp = self.call("handshake", {
                "protocol": PROTOCOL_VERSION,
                "client_version": "wdclaude",
            }, timeout=self.config.handshake_timeout)
        except HelperError:
            self.stop()
            raise
        self._handshake_info = resp if isinstance(resp, dict) else {}
        caps = self._handshake_info.get("capabilities") or []
        self._capabilities = [str(c) for c in caps] if isinstance(caps, list) else []
        return self._handshake_info


    def _start_process_locked(self) -> None:
        """启动子进程与读写线程（调用方需持锁）。"""
        self._kill_process_locked()
        cmd = self._helper_command()
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        creationflags = 0
        if sys.platform.startswith("win"):
            # 不弹黑窗；不脱离父进程会话（保证 EOF 随父进程退出）
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        except OSError as e:
            self._last_error = str(e)
            self._proc = None
            raise HelperError(
                ERR_HELPER_UNAVAILABLE,
                f"辅助进程启动失败: {e}（命令: {' '.join(cmd)}）",
            )
        self._started_at = time.time()
        self._eof_flag.clear()
        self._reader_alive = True
        self._stdout_thread = threading.Thread(
            target=self._stdout_reader, name="cua-helper-stdout", daemon=True
        )
        self._stdout_thread.start()
        self._stderr_thread = threading.Thread(
            target=self._stderr_reader, name="cua-helper-stderr", daemon=True
        )
        self._stderr_thread.start()


    def stop(self) -> None:
        """优雅停止辅助进程（关闭 stdin 使其 EOF 自退出，超时则强杀）。"""
        with self._lock:
            proc = self._proc
            self._proc = None
            self._reader_alive = False
            if proc is None:
                return
            try:
                if proc.poll() is None and proc.stdin:
                    proc.stdin.close()  # EOF → 辅助进程自退出
            except Exception:
                pass
            try:
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            # 唤醒所有等待者，避免主线程卡死
            for q in list(self._pending.values()):
                try:
                    q.put({"id": 0, "ok": False, "error": {
                        "code": ERR_HELPER_CRASHED, "message": "辅助进程已停止"}})
                except Exception:
                    pass
            self._pending.clear()


    def _kill_process_locked(self) -> None:
        """强杀当前子进程（看门狗/重连用）。"""
        proc = self._proc
        if proc is None:
            return
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass
        self._proc = None
        self._reader_alive = False


    # ---------------- 收发线程 ----------------
    def _stdout_reader(self) -> None:
        """按行读 stdout，把响应/事件分发给等待者。"""
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                line = (line or "").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    # 协议畸形：跳过并记录（不打断读取线程）
                    continue
                if not isinstance(msg, dict):
                    continue
                rid = msg.get("id")
                if rid is not None:
                    with self._lock:
                        q = self._pending.pop(int(rid), None)
                    if q is not None:
                        q.put(msg)
                else:
                    # 事件（无 id）：入队留给上层拉取
                    self._push_event(msg)
        except Exception:
            pass
        finally:
            # stdout EOF：子进程已退出，唤醒所有等待者
            self._reader_alive = False
            self._eof_flag.set()
            with self._lock:
                for rid, q in list(self._pending.items()):
                    try:
                        q.put({"id": rid, "ok": False, "error": {
                            "code": ERR_HELPER_CRASHED,
                            "message": "辅助进程输出流已结束（进程退出）"}})
                    except Exception:
                        pass
                self._pending.clear()


    def _stderr_reader(self) -> None:
        """日志走 stderr：只做最后一行记录（诊断用）。"""
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                text = (line or "").strip()
                if text:
                    self._last_error = text[:300]
        except Exception:
            pass


    def _push_event(self, msg: Dict[str, Any]) -> None:
        with self._events_lock:
            if len(self._events) > 200:
                self._events = self._events[-100:]
            self._events.append(msg)


    def drain_events(self) -> List[Dict[str, Any]]:
        """拉取自上次调用以来的事件（弹窗/窗口关闭等）。"""
        with self._events_lock:
            out = list(self._events)
            self._events.clear()
        return out


    # ---------------- 请求/响应 ----------------
    def _next_id(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq


    def call(self, method: str, params: Optional[Dict[str, Any]] = None,
             timeout: Optional[float] = None) -> Any:
        """发送请求并等待响应（同步）。失败抛 HelperError。"""
        if self._in_process is not None:
            return self._inproc_call(method, params or {})

        timeout = float(timeout if timeout is not None else self.config.request_timeout)
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                # 崩溃重连（限次数）
                if self.config.auto_restart and self._restarts < self.config.max_restarts:
                    self._restarts += 1
                    try:
                        self._start_process_locked()
                        proc = self._proc
                    except HelperError:
                        raise
                else:
                    raise HelperError(
                        ERR_HELPER_CRASHED,
                        f"辅助进程未运行或已崩溃（{self._last_error[:120]}）",
                    )
            if proc is None or proc.stdin is None:
                raise HelperError(ERR_HELPER_UNAVAILABLE, "辅助进程未启动")
            rid = self._next_id()
            q: "queue.Queue[Dict[str, Any]]" = queue.Queue()
            self._pending[rid] = q
            payload = {"id": rid, "method": method, "params": params or {}}
            try:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception as e:
                self._pending.pop(rid, None)
                # 写失败 → 进程多半已死，标记待重连
                self._last_error = str(e)
                raise HelperError(ERR_HELPER_CRASHED, f"向辅助进程写入失败: {e}")

        try:
            msg = q.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(rid, None)
            # 看门狗：超时无响应 → 强杀并重启（会话状态作废）
            self._restart_on_watchdog(f"请求 {method} 超时（{timeout:.1f}s）")
            raise HelperError(ERR_TIMEOUT, f"请求 {method} 超时（{timeout:.1f}s），辅助进程已重启")

        if not isinstance(msg, dict):
            raise HelperError(ERR_PROTOCOL, "辅助进程响应不是 JSON 对象")
        if msg.get("ok"):
            return msg.get("result")
        err = msg.get("error") or {}
        code = str(err.get("code") or ERR_INTERNAL)
        message = str(err.get("message") or "")
        if code == ERR_HELPER_CRASHED:
            self._restart_on_watchdog(message or "辅助进程崩溃")
        raise HelperError(code, message)


    def _inproc_call(self, method: str, params: Dict[str, Any]) -> Any:
        """替身后端调用：直接委派给替身对象的方法。"""
        helper = self._in_process
        fn = getattr(helper, method, None)
        if fn is None:
            raise HelperError(
                ERR_CAPABILITY_MISSING,
                f"替身辅助进程未实现方法: {method}",
            )
        try:
            return fn(**params)
        except HelperError:
            raise
        except TypeError as e:
            raise HelperError(ERR_INTERNAL, f"替身调用参数错误: {e}")
        except Exception as e:
            raise HelperError(ERR_INTERNAL, f"替身调用异常: {e}")


    def _restart_on_watchdog(self, reason: str) -> None:
        """看门狗重启：强杀 + 重启 + 清空会话状态（ref 表由上层清空）。"""
        with self._lock:
            self._kill_process_locked()
            self._last_error = reason
            if self.config.auto_restart and self._restarts < self.config.max_restarts:
                self._restarts += 1
                try:
                    self._start_process_locked()
                    # 重新握手（失败不影响本次错误返回）
                    try:
                        self.call("handshake", {"protocol": PROTOCOL_VERSION,
                                                "client_version": "wdclaude"},
                                  timeout=self.config.handshake_timeout)
                    except HelperError:
                        pass
                except HelperError:
                    pass


    # ---------------- 能力查询 ----------------
    def capabilities(self) -> List[str]:
        """已握手的能力功能位清单。"""
        return list(self._capabilities)


    def has_capability(self, cap: str) -> bool:
        return str(cap) in self._capabilities


    def handshake_info(self) -> Dict[str, Any]:
        return dict(self._handshake_info)


    def last_error(self) -> str:
        return self._last_error
