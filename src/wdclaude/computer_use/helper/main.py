"""辅助进程入口（L3 独立可执行体）。

启动：python -u helper/main.py [--stub]
- 默认后端：Windows UIA（windows_uia.WindowsUiaBackend），失败降级为 stub
- 协议：stdout 每行一个 JSON；日志写 stderr
- 父进程 stdin 关闭（EOF）→ 立即自退出，杜绝僵尸进程

本文件可独立运行（不依赖主进程运行状态），也可被 C#/.NET 版本整体替换：
IPC 协议不变（设计稿第二章「可选备用」）。
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict


def _log(msg: str) -> None:
    """日志一律写 stderr（stdout 专供协议）。"""
    try:
        sys.stderr.write(str(msg) + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _select_backend(force_stub: bool) -> Any:
    """选择后端：Windows UIA，失败或 --stub 时降级为替身。"""
    if not force_stub:
        try:
            from wdclaude.computer_use.helper.windows_uia import WindowsUiaBackend
            return WindowsUiaBackend()
        except Exception as e:
            _log(f"[cua-helper] Windows UIA 后端不可用，降级为替身后端: {e}")
    from wdclaude.computer_use.helper.stub_helper import StubHelper
    return StubHelper()


def _send(obj: Dict[str, Any]) -> None:
    """输出一行 JSON 到 stdout 并 flush。"""
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except Exception as e:
        _log(f"[cua-helper] 输出失败: {e}")


def _dispatch(backend: Any, method: str, params: Dict[str, Any]) -> Any:
    """把方法调用分发到后端（缺失方法返回 capability_missing）。"""
    fn = getattr(backend, str(method), None)
    if fn is None:
        raise LookupError(f"未实现方法: {method}")
    return fn(**(params or {}))


def main(argv: list) -> int:
    """stdio JSON 循环主入口。"""
    force_stub = "--stub" in argv
    backend = _select_backend(force_stub)
    _log(f"[cua-helper] 启动，后端={type(backend).__name__}")

    for line in sys.stdin:
        line = (line or "").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as e:
            _send({"id": 0, "ok": False, "error": {
                "code": "protocol_error", "message": f"非法 JSON: {e}"}})
            continue
        rid = req.get("id")
        method = str(req.get("method") or "")
        params = req.get("params") or {}
        try:
            result = _dispatch(backend, method, params)
            _send({"id": rid, "ok": True, "result": result})
            if method == "shutdown":
                break
        except LookupError as e:
            _send({"id": rid, "ok": False, "error": {
                "code": "capability_missing", "message": str(e)}})
        except ValueError as e:
            _send({"id": rid, "ok": False, "error": {
                "code": "invalid_params", "message": str(e)}})
        except Exception as e:
            _log(f"[cua-helper] 执行 {method} 异常: {e}")
            _send({"id": rid, "ok": False, "error": {
                "code": "internal_error", "message": str(e)}})

    # stdin EOF → 自退出（防僵尸进程）
    _log("[cua-helper] stdin 已关闭，退出")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
