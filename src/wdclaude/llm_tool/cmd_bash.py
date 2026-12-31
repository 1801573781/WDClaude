import re
import subprocess

# ANSI/VT 转义序列清理：
# 子进程（npm/git/node 等）输出常含 \x1b[?25l（隐藏光标）、\x1b[?7l（关闭自动
# 换行 DECAWM）、\x1b[2K\r（行擦除）等控制码。若不清理，会随工具结果打印到终端，
# 篡改 VT 状态机（DECAWM/DECSTBM/光标可见性），导致后续输出与用户输入在行尾
# 不自动换行、回行首覆盖已有内容（间歇性复现：仅当 bash 输出恰好携带控制码时触发）。
# 在源头剥离后，LLM 上下文与 CLI 显示均不受污染。
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;:?]*[ -/]*[@-~]")          # CSI 序列（含 private）
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")  # OSC 序列（如改窗口标题）
_ANSI_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")                       # 单字符转义序列


def _strip_ansi(text: str) -> str:
    """移除子进程输出中的 ANSI/VT 转义序列，返回纯文本。

    同时清理裸 \r（回车字符）：终端将其解释为"光标回行首"，
    残留在输出中会导致后续字符覆盖行首内容。保留 \r\n 正常换行。
    """
    if not text:
        return text
    text = _ANSI_CSI_RE.sub("", text)
    text = _ANSI_OSC_RE.sub("", text)
    text = _ANSI_ESC_RE.sub("", text)
    # 先保护 \r\n，再剥离裸 \r，最后还原
    text = text.replace("\r\n", "\x00RN\x00")
    text = text.replace("\r", "")
    return text.replace("\x00RN\x00", "\r\n")


# 严禁终止/重启自身后端进程（wdclaude 是 AI 的宿主，杀掉它等于自杀：会话立即中断，
# 而 AI 寄生在该进程内，没有能力把自己重新拉起）。此拦截是硬防线，系统提示词只是软提醒。
_SELF_RESTART_PATTERNS = [
    (re.compile(r"\bstop-process\b", re.I), "Stop-Process"),
    (re.compile(r"\btaskkill\b", re.I), "taskkill"),
    (re.compile(r"\btskill\b", re.I), "tskill"),
    (re.compile(r"\bkill\b\s*-|taskkill", re.I), "kill"),
    (re.compile(r"\bstart_web\.bat\b", re.I), "启动 start_web.bat"),
    (re.compile(r"wdclaude\b[^\n]*--web", re.I), "重跑 wdclaude --web"),
    (re.compile(r"wmic\b[^\n]*process[^\n]*delete", re.I), "wmic 删除进程"),
]

# LLM 可能输出占位符作为命令，必须检测并拒绝
# 注意：只能整体精确匹配，禁止子串匹配——否则含 "bash" 子串的合法命令
# （如 echo hello_cmd_bash）会被误拦。
_INVALID_COMMAND_TOKENS = ["命令", "shell 命令", "<bash>", "bash"]


def _is_placeholder_command(text: str) -> bool:
    """整条命令是否只是占位符（LLM 误输出的 <bash>/bash/命令 等）。

    只做整体比较，不做子串匹配：合法命令里出现 bash 字样不应被拒绝。
    """
    raw = (text or "").strip()
    if not raw:
        return False
    if raw in _INVALID_COMMAND_TOKENS:
        return True
    norm = raw.strip("<>/ ").lower()
    return any(norm == tok.strip("<>/ ").lower() for tok in _INVALID_COMMAND_TOKENS)
# 严禁用外部命令搜索文件内容（findstr 受代码页影响，PowerShell 受执行策略影响），文件搜索应走 <file_view>
_FILE_SEARCH_BLOCKLIST = [
    "findstr", "Select-String", "grep", "rg ", "ag ",
    "find ", "awk ", "sed ",
]


def _is_interrupted() -> bool:
    """安全点轮询：优雅退出/Web 中断标志是否已置位。"""
    try:
        from wdclaude.utility.shutdown import shutdown_mgr

        return bool(shutdown_mgr.is_interrupted())
    except Exception:
        return False


def _kill_tree(proc) -> None:
    """终止子进程及其整棵进程树（Windows 用 taskkill /T；其他平台回退 kill）。"""
    try:
        import subprocess as _sp
        import sys as _sys

        if _sys.platform == "win32":
            _sp.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=10,
            )
            return
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def tool_bash(command: str) -> str:
    """执行 shell 命令"""
    stripped = command.strip()
    if not stripped:
        return "[BLOCKED] 无效命令：空命令。请提供实际的 shell 命令。"
    if _is_placeholder_command(stripped):
        return f"[BLOCKED] 无效命令：'{command}'。请提供真实的 shell 命令，例如 dir、echo 等。"

    # 安全点轮询：Web 停止按钮 / CLI Ctrl+C 已请求中断时，不再启动新命令
    if _is_interrupted():
        return (
            "[INTERRUPTED] 收到中断请求，未执行命令。\n"
            "任务正在安全退出，不要再发起新的工具调用。"
        )

    # 拦截终止/重启自身后端的命令：AI 运行在 wdclaude 进程内，杀掉它 = 自杀
    for pattern, label in _SELF_RESTART_PATTERNS:
        if pattern.search(stripped):
            return (
                f"[BLOCKED] 禁止终止或重启 wdclaude 自身后端：'{command}'（命中：{label}）。\n"
                f"原因：你正运行在该后端进程内部，杀掉它会让当前会话立即中断，且你无法把它重新拉起。\n"
                f"正确做法：改完代码或配置后，在回复中明确告诉用户「请手动重启 wdclaude 后端（start_web.bat）」。"
            )

    # 拦截文件内容搜索命令（findstr 受代码页影响，PowerShell 受执行策略影响）
    cmd_lower = stripped.lower()
    for blocked in _FILE_SEARCH_BLOCKLIST:
        if blocked.lower() in cmd_lower:
            return (
                f"[BLOCKED] 禁止用外部命令搜索文件内容：'{command}'。\n"
                f"原因：findstr/Select-String/grep 等命令受 Windows 代码页和 PowerShell 执行策略影响，\n"
                f"对 UTF-8 文件极易因 GBK 解码失败而崩溃。\n"
                f"正确做法：使用 <file_view> 读取文件后在上下文中分析，不要依赖外部命令行工具进行内容搜索。"
            )

    import os
    import subprocess as _sp
    import tempfile
    import time

    timeout_seconds = 30
    # 先切换 CMD 代码页为 UTF-8（65001），避免中文输出乱码
    full_command = f"chcp 65001 >nul 2>&1 && {command}"

    # 输出重定向到临时文件而不是 PIPE：
    # 子进程（chrome / robocopy 等）会继承句柄；用 PIPE 时，即使 timeout 到期
    # 杀掉 cmd.exe，subprocess.run 内部再次 communicate() 仍要等所有孙进程
    # 关闭管道——表现为永远卡在 bash 工具调用里（两次事故的根因）。
    out_path = os.path.join(
        tempfile.gettempdir(), f"wdclaude_bash_{os.getpid()}_{time.time_ns()}.out"
    )
    err_path = out_path + ".err"
    try:
        with open(out_path, "wb") as fout, open(err_path, "wb") as ferr:
            proc = _sp.Popen(
                full_command, shell=True, stdin=_sp.DEVNULL,
                stdout=fout, stderr=ferr,
            )
    except Exception as e:
        return f"执行错误：{e}"

    # 轮询等待：既响应超时，也响应中断标志（这样 Web 停止按钮能打断长命令）
    timed_out = False
    interrupted = False
    deadline = time.monotonic() + timeout_seconds
    while proc.poll() is None:
        if _is_interrupted():
            interrupted = True
            _kill_tree(proc)
            break
        if time.monotonic() >= deadline:
            timed_out = True
            _kill_tree(proc)
            break
        time.sleep(0.2)
    try:
        proc.wait(timeout=5)
    except Exception:
        _kill_tree(proc)

    def _read_temp(path: str) -> str:
        try:
            with open(path, "rb") as f:
                return f.read(2_000_000).decode("utf-8", errors="replace")
        except Exception:
            return ""

    stdout_text = _strip_ansi(_read_temp(out_path))
    stderr_text = _strip_ansi(_read_temp(err_path))
    for p in (out_path, err_path):
        try:
            os.remove(p)
        except Exception:
            pass

    if interrupted:
        tail = (stdout_text or stderr_text)[-2000:]
        return "[INTERRUPTED] 收到中断请求，已终止命令及其子进程。" + (f"\n{tail}" if tail else "")
    if timed_out:
        tail = (stdout_text or stderr_text)[-2000:]
        msg = (
            f"[TIMEOUT] 命令超过 {timeout_seconds} 秒未结束，已终止其进程树。\n"
            "提示：不要用 bash 启动长期驻留的 GUI/后台进程（如 chrome、start ...）；"
            "浏览器操作请用 Computer Use / Browser Use 工具。"
        )
        return msg + (f"\n已捕获输出（尾部）：\n{tail}" if tail else "")

    output = stdout_text
    if stderr_text:
        output += f"\n[stderr]\n{stderr_text}"
    if proc.returncode not in (0, None):
        output += f"\n[exit code {proc.returncode}]"
    return output or "（命令执行完毕，无输出）"
