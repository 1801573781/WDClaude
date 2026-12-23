"""Web 端认证（规格 13.2 D4）。

- 必须登录后才能使用 Web UI：未登录 REST 返回 401，WebSocket 握手拒绝。
- 口令来源优先级：
  1. 环境变量 ``WDCLAUDE_WEB_PASSWORD``
  2. ``.wdclaude/config/webui.yaml`` 中的口令哈希
  3. 首次启动随机生成并打印到控制台（仅一次性提示）
- 口令仅存哈希（PBKDF2-SHA256 + 随机盐），不落明文。
- 登录成功签发会话 Token；持久化到 ``webui_tokens.json``，服务重启不丢登录态。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from ..utility.dir_settings import DEFAULT_USERNAME
from .storage import repo_root

__all__ = ["AuthManager", "get_auth"]

_ITERATIONS = 120_000
_TOKEN_TTL_SECONDS = 7 * 24 * 3600  # 7 天


def _hash_password(password: str, salt: str) -> str:
    """PBKDF2-SHA256 口令哈希。"""

    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), _ITERATIONS
    )
    return digest.hex()


class AuthManager:
    """单用户口令认证 + 会话 Token。"""

    def __init__(
        self,
        config_dir: Optional[Path] = None,
        token_ttl: int = _TOKEN_TTL_SECONDS,
        password: Optional[str] = None,
    ) -> None:
        self._config_dir = Path(config_dir) if config_dir else (repo_root() / ".wdclaude" / "config")
        self._config_dir.mkdir(parents=True, exist_ok=True)
        self._token_ttl = int(token_ttl)
        self._salt = ""
        self._password_hash = ""
        self._tokens: Dict[str, Dict[str, Any]] = {}
        self._usernames: Dict[str, str] = {}
        self._lock = threading.Lock()
        self._plain_password: Optional[str] = None  # 仅首次生成时短暂保留（用于打印提示）
        # 先在进程外恢复已签发的 Token，再确定口令来源：
        # 这样重启服务不会把浏览器里的登录态全部作废（除非口令被显式重置）。
        self._load_tokens()
        self._init_password(password)

    # ---------- 口令初始化 ----------

    def _webui_config_path(self) -> Path:
        return self._config_dir / "webui.yaml"

    def _init_password(self, override: Optional[str]) -> None:
        """按优先级确定口令来源。"""

        if override:
            # 显式口令（--web-password 等）：立即生效并持久化，后续启动无需再传
            self._set_password(override, persist=True)
            # 重置口令即视为吊销既有登录态，避免旧 Cookie 继续可用
            self._clear_tokens()
            return

        env_password = os.environ.get("WDCLAUDE_WEB_PASSWORD", "").strip()
        if env_password:
            self._set_password(env_password)
            return

        stored = self._load_stored_hash()
        if stored:
            self._salt, self._password_hash = stored
            return

        # 首次启动：随机生成口令并写入哈希
        generated = secrets.token_urlsafe(9)
        self._set_password(generated, persist=True)
        self._plain_password = generated

    def _load_stored_hash(self) -> Optional[Tuple[str, str]]:
        path = self._webui_config_path()
        if not path.exists():
            return None
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        salt, digest = "", ""
        for line in text.splitlines():
            lowered = line.strip()
            if lowered.startswith("password_salt:"):
                salt = lowered.split(":", 1)[1].strip().strip("'\"")
            elif lowered.startswith("password_hash:"):
                digest = lowered.split(":", 1)[1].strip().strip("'\"")
        if salt and digest:
            return salt, digest
        return None

    def _set_password(self, password: str, persist: bool = False) -> None:
        self._salt = secrets.token_hex(16)
        self._password_hash = _hash_password(password, self._salt)
        if persist:
            self._persist_hash()

    def _persist_hash(self) -> None:
        path = self._webui_config_path()
        lines = [
            "# WDClaude Web UI 配置（口令仅存哈希，不落明文）",
            f"password_salt: {self._salt}",
            f"password_hash: {self._password_hash}",
        ]
        try:
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass

    # ---------- Token 持久化 ----------

    def _tokens_path(self) -> Path:
        return self._config_dir / "webui_tokens.json"

    def _load_tokens(self) -> None:
        """从磁盘恢复未过期的登录 Token（文件缺失/损坏时静默忽略）。"""

        path = self._tokens_path()
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        items = raw.get("tokens") if isinstance(raw, dict) else raw
        if not isinstance(items, dict):
            return
        now = time.time()
        restored: Dict[str, Dict[str, Any]] = {}
        for token, record in items.items():
            if not isinstance(record, dict):
                continue
            try:
                expires_at = float(record.get("expires_at") or 0)
            except (TypeError, ValueError):
                continue
            if expires_at < now:
                continue
            restored[str(token)] = {
                "token": str(token),
                "username": str(record.get("username") or DEFAULT_USERNAME),
                "issued_at": float(record.get("issued_at") or now),
                "expires_at": expires_at,
            }
        if restored:
            self._tokens.update(restored)
            for tok, rec in restored.items():
                self._usernames[tok] = str(rec.get("username") or DEFAULT_USERNAME)

    def _save_tokens(self) -> None:
        """把 Token 表原子写入磁盘（仅存 Token 与时间戳，不落口令）。"""

        path = self._tokens_path()
        payload = {"tokens": self._tokens}
        tmp = path.with_suffix(".json.tmp")
        try:
            self._config_dir.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass

    def _clear_tokens(self) -> None:
        """吊销全部登录 Token 并同步磁盘。"""

        with self._lock:
            self._tokens.clear()
            self._usernames.clear()
            self._save_tokens()

    # ---------- 首次生成口令提示 ----------

    def consume_generated_password(self) -> Optional[str]:
        """取出首次启动随机生成的口令（仅一次）。"""

        value = self._plain_password
        self._plain_password = None
        return value

    # ---------- 登录 / 校验 ----------

    def verify_password(self, password: str) -> bool:
        if not password or not self._password_hash:
            return False
        digest = _hash_password(password, self._salt)
        return hmac.compare_digest(digest, self._password_hash)

    def login(self, password: str, username: str = DEFAULT_USERNAME) -> Optional[Dict[str, Any]]:
        """校验口令并签发 Token；失败返回 None。

        username 默认 adm（与既有口令配套的默认账号）。
        """

        if not self.verify_password(password):
            return None
        name = str(username or "").strip() or DEFAULT_USERNAME
        token = secrets.token_urlsafe(24)
        now = time.time()
        record = {
            "token": token,
            "username": name,
            "issued_at": now,
            "expires_at": now + self._token_ttl,
        }
        with self._lock:
            self._tokens[token] = record
            self._usernames[token] = name
            self._save_tokens()
        return record

    def username_of(self, token: Optional[str]) -> str:
        """返回 Token 对应的用户名（无效时返回默认用户名）。"""

        if not token:
            return DEFAULT_USERNAME
        record = self._tokens.get(token)
        if record is not None:
            return str(record.get("username") or DEFAULT_USERNAME)
        return self._usernames.get(token) or DEFAULT_USERNAME

    def logout(self, token: str) -> None:
        with self._lock:
            if self._tokens.pop(token, None) is not None:
                self._usernames.pop(token, None)
                self._save_tokens()

    def is_valid(self, token: Optional[str]) -> bool:
        if not token:
            return False
        record = self._tokens.get(token)
        if record is None:
            return False
        if record["expires_at"] < time.time():
            with self._lock:
                self._tokens.pop(token, None)
                self._save_tokens()
            return False
        return True

    def extract_token(self, headers: Dict[str, str], cookies: Optional[Dict[str, str]] = None) -> Optional[str]:
        """从 Authorization 头或 Cookie 中提取 Token。"""

        auth_header = ""
        for key, value in (headers or {}).items():
            if key.lower() == "authorization":
                auth_header = str(value)
                break
        if auth_header.lower().startswith("bearer "):
            return auth_header[7:].strip()
        if cookies:
            token = cookies.get("wdclaude_token")
            if token:
                return token
        return None

    def cleanup_expired(self) -> int:
        now = time.time()
        with self._lock:
            expired = [t for t, rec in self._tokens.items() if rec["expires_at"] < now]
            for token in expired:
                self._tokens.pop(token, None)
            if expired:
                self._save_tokens()
        return len(expired)


_AUTH: Optional[AuthManager] = None


def get_auth(password: Optional[str] = None, rebuild: bool = False) -> AuthManager:
    """返回全局唯一的认证管理器。

    Args:
        password: 显式口令（传入时重建管理器，便于测试与显式配置）。
        rebuild: 强制重建。
    """

    global _AUTH
    if _AUTH is None or rebuild or password is not None:
        _AUTH = AuthManager(password=password)
    return _AUTH


def reset_auth() -> None:
    """清除全局认证管理器（测试用）。"""

    global _AUTH
    _AUTH = None
