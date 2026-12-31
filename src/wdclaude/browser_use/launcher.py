"""Chrome 启动与端口探测（设计稿 2.3 / 7.1 / 11）。

职责：
- 发现 Chrome / Edge 可执行路径（配置优先 -> Windows 注册表 / 常见安装路径）
- 选择空闲端口（配置 cdp_port=0 时）
- 启动专用 profile 的 Chrome（--remote-debugging-port + --user-data-dir）
- attach 模式探测（GET /json/version）
- 连接失败时给出可执行的命令行指引

约束：仅使用 127.0.0.1；不监听公网；attach 受 attach_enabled 开关约束。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, List, Optional, Tuple


# 常见安装路径（Windows）
_WIN_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
)


def find_free_port() -> int:
    """选一个本地空闲端口（绑定 127.0.0.1:0 后立即释放）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        try:
            s.close()
        except Exception:
            pass


def find_browser_exe(configured: str = "") -> str:
    """发现浏览器可执行路径。找不到返回空串。"""
    if configured and Path(configured).exists():
        return configured
    for p in _WIN_CANDIDATES:
        if Path(p).exists():
            return p
    # 环境变量兜底
    for env in ("WDCLAUDE_BROWSER_PATH", "CHROME_PATH"):
        v = os.environ.get(env, "")
        if v and Path(v).exists():
            return v
    # PATH 查找
    for name in ("chrome.exe", "msedge.exe", "chrome", "google-chrome", "chromium"):
        found = _which(name)
        if found:
            return found
    return ""


def _which(name: str) -> str:
    try:
        from shutil import which
        return which(name) or ""
    except Exception:
        return ""


def http_get_json(url: str, timeout: float = 2.0) -> Optional[dict]:
    """HTTP GET 并解析 JSON（失败返回 None）。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)
    except Exception:
        return None


def probe_cdp(host: str, port: int, timeout: float = 1.5) -> Optional[dict]:
    """探测该端口是否是 CDP 端点（失败返回 None）。"""
    if not port:
        return None
    return http_get_json(f"http://{host}:{port}/json/version", timeout=timeout)


class Launcher:
    """浏览器启动器（launch / attach）。"""

    def __init__(self, cfg: Any = None, verbose_banner: bool = False):
        self.cfg = cfg
        self.host = str(getattr(cfg, "cdp_host", "127.0.0.1") or "127.0.0.1")
        self.cfg_port = int(getattr(cfg, "cdp_port", 0) or 0)
        self.mode = str(getattr(cfg, "mode", "launch") or "launch").lower()
        self.headless = bool(getattr(cfg, "headless", False))
        self.auto_launch = bool(getattr(cfg, "auto_launch", True))
        self.attach_enabled = bool(getattr(cfg, "attach_enabled", False))
        self.chrome_path = str(getattr(cfg, "chrome_path", "") or "")
        self.user_data_dir = str(getattr(cfg, "user_data_dir", "") or "")
        self.request_timeout = float(getattr(cfg, "request_timeout", 20.0) or 20.0)
        self._proc: Optional[subprocess.Popen] = None
        self._port: int = 0
        self._owned = False  # 是否由本进程启动（end_session 时才允许关闭）


    # ---------------- 状态 ----------------
    @property
    def port(self) -> int:
        return self._port


    @property
    def owned(self) -> bool:
        return self._owned


    def cdp_base(self) -> str:
        return f"http://{self.host}:{self._port}"


    # ---------------- 连接 ----------------
    def ensure_connected(self) -> Tuple[bool, str]:
        """确保有一个可用的 CDP 端口。返回 (ok, message)。"""
        # 1) 已探测过端口且仍可用
        if self._port and probe_cdp(self.host, self._port, self.request_timeout) is not None:
            return True, ""

        # 2) 配置了固定端口 -> 直接探测
        if self.cfg_port:
            if probe_cdp(self.host, self.cfg_port, self.request_timeout) is not None:
                self._port = self.cfg_port
                return True, ""
            if self.mode == "attach":
                return False, self._attach_guide()

        # 3) attach 模式：仅当显式允许
        if self.mode == "attach":
            if not self.attach_enabled:
                return False, \
                    "attach 模式被禁止（需在配置中开启 browser_use.attach_enabled=true），" \
                    "或改用 mode=launch\n" + self._launch_guide()
            return False, self._attach_guide()

        # 4) launch 模式
        if not self.auto_launch:
            return False, "auto_launch 已关闭，且未探测到可用 CDP 端点\n" + self._launch_guide()

        ok, msg = self._launch_browser()
        if ok:
            return True, ""
        return False, msg + "\n" + self._launch_guide()


    def _launch_browser(self) -> Tuple[bool, str]:
        exe = find_browser_exe(self.chrome_path)
        if not exe:
            return False, ("未找到 Chrome / Edge 可执行文件；"
                           "请在配置 browser_use.chrome_path 中指定绝对路径")

        port = self.cfg_port or find_free_port()
        profile = self._resolve_profile_dir()
        try:
            profile.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            return False, f"无法创建浏览器 profile 目录 {profile}: {e}"

        args: List[str] = [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={str(profile)}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-popup-blocking",
            "--disable-notifications",
        ]
        if self.headless:
            args.append("--headless=new")
            args.append("--disable-gpu")
        args.append("about:blank")

        try:
            creationflags = 0
            if sys.platform.startswith("win"):
                creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            self._proc = subprocess.Popen(  # noqa: S603
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except Exception as e:
            return False, f"启动浏览器失败: {e}"

        # 等待端口就绪（最长约 20 秒）
        deadline = time.time() + max(5.0, self.request_timeout)
        while time.time() < deadline:
            if probe_cdp(self.host, port, 1.5) is not None:
                self._port = port
                self._owned = True
                return True, ""
            if self._proc.poll() is not None:
                return False, f"浏览器进程已退出（exit={self._proc.returncode}）"
            time.sleep(0.3)
        return False, f"等待 CDP 端口 {port} 就绪超时"


    def _resolve_profile_dir(self) -> Path:
        if self.user_data_dir:
            p = Path(self.user_data_dir)
            if p.is_absolute():
                return p
        try:
            from wdclaude.paths import paths as _paths
            base = Path(_paths.data_root)
        except Exception:
            base = Path.cwd() / ".wdclaude"
        if self.user_data_dir:
            return base / self.user_data_dir
        return base / "browser_use" / "profile"


    def _launch_guide(self) -> str:
        exe = find_browser_exe(self.chrome_path) or r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        port = self.cfg_port or 9222
        return ("可手动启动浏览器（带调试端口）后重试，或开启 mode=launch + auto_launch=true 让 wdclaude 自启：\n"
                f'  "{exe}" --remote-debugging-port={port} '
                f'--user-data-dir="<你的profile目录>" about:blank')


    def _attach_guide(self) -> str:
        return ("未能连上已有的 CDP 端点（attach 模式）。请确认浏览器已带调试端口启动，"
                f"且端口 {self.cfg_port or 9222} 可访问：\n" + self._launch_guide())


    # ---------------- 关闭 ----------------
    def shutdown(self, force: bool = False) -> None:
        """关闭浏览器：仅当是本进程 launch 的才关闭（attach 的用户浏览器不动）。"""
        if not self._owned:
            return
        self._owned = False
        proc = self._proc
        self._proc = None
        self._port = 0
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    if force:
                        proc.kill()
        except Exception:
            pass
