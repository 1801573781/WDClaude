"""会话与消息路由（规格 6.1）。

覆盖：新建/列表/详情/删除/重命名、发送消息、中断、回答、斜杠命令、
事件补齐、token 统计、导出会话。
"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..adapters import ask_user_bridge
from ..storage import conversations_dir
from . import deps
from .common import current_username, error, ok, require_auth, run_sync

__all__ = ["router"]

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


def _sessions() -> Any:
    return deps.sessions


def _guard(request: Request) -> Any:
    return require_auth(request)


@router.post("")
async def create_conversation(request: Request) -> Any:
    """新建会话。"""

    deny = _guard(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    title = str(body.get("title") or "新会话")
    project_root = str(body.get("project_root") or "")
    record = await run_sync(_sessions().create, title, project_root)
    return ok({"conversation": record, "id": record["id"]})


@router.get("")
async def list_conversations(request: Request) -> Any:
    deny = _guard(request)
    if deny:
        return deny
    items = await run_sync(_sessions().store.list)
    return ok({"items": items, "total": len(items)})


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: str, request: Request) -> Any:
    deny = _guard(request)
    if deny:
        return deny
    record = await run_sync(_sessions().store.get, conversation_id)
    if record is None:
        return error("NOT_FOUND", "会话不存在", status=404)
    return ok({"conversation": record})


@router.delete("/{conversation_id}")
async def delete_conversation(conversation_id: str, request: Request) -> Any:
    deny = _guard(request)
    if deny:
        return deny
    deleted = await run_sync(_sessions().delete, conversation_id)
    if not deleted:
        return error("NOT_FOUND", "会话不存在", status=404)
    return ok({"deleted": True, "id": conversation_id})


@router.post("/{conversation_id}/rename")
async def rename_conversation(conversation_id: str, request: Request) -> Any:
    deny = _guard(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    record = await run_sync(
        _sessions().rename, conversation_id, str(body.get("title") or "新会话")
    )
    if record is None:
        return error("NOT_FOUND", "会话不存在", status=404)
    return ok({"conversation": record})


@router.post("/{conversation_id}/message")
async def send_message(conversation_id: str, request: Request) -> Any:
    """发送用户消息（立即返回 202，执行在 worker 线程中进行）。"""

    deny = _guard(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    message = str(body.get("message") or body.get("text") or "").strip()
    if not message:
        return error("EMPTY_MESSAGE", "消息内容不能为空", status=400)

    entry = await run_sync(_sessions().get_or_create, conversation_id)
    if entry is None:
        return error("NOT_FOUND", "会话不存在", status=404)

    # 标题是否还需要大模型总结：只有「已由大模型总结」（llm）或「用户重命名」（user）
    # 视为定稿；历史数据没有来源标记（标题是原文抄录）会在这里补做一次总结
    from ..storage.conversation_store import needs_summary_title

    record = await run_sync(_sessions().store.get, conversation_id)
    source = await run_sync(_sessions().store.title_source, conversation_id)
    need_title = needs_summary_title(source)
    # 总结的取材：始终取「最早一条用户输入」，而不是当前这条
    earliest_input = ""
    if need_title:
        try:
            from ..storage.conversation_store import derive_full_title

            earliest_input = derive_full_title((record or {}).get("messages"))
        except Exception:  # noqa: BLE001
            earliest_input = ""

    # 记录用户消息到对话记录
    await run_sync(
        _sessions().store.append_message,
        conversation_id,
        {"role": "user", "content": message, "ts": _now_iso(), "type": "user"},
    )

    runtime = entry.runtime
    # 同步当前用户名（产出目录一级子目录 = 用户名）
    try:
        from ...paths import set_username

        set_username(current_username(request))
    except Exception:  # noqa: BLE001
        pass
    # 登记活跃会话，供 AskUserQuestion 的 provider 推送事件
    ask_user_bridge.set_current_conversation(
        conversation_id,
        emitter=lambda event_type, payload: entry.event_bus.push(event_type, payload),
    )
    try:
        result = runtime.send(message)
    finally:
        ask_user_bridge.set_current_conversation(None)

    if not result.get("ok"):
        return error(str(result.get("code") or "BUSY"), str(result.get("message") or ""), status=409)

    # 用 LLM 对「最早一条用户输入」做总结，生成会话标题（参考 DeepSeek 的做法：
    # 简短主题词，而不是把原对话抄进标题）；失败时保留 append_message 写入的派生
    # 兜底标题，下次发消息时会再次尝试总结
    if need_title:
        title_source = earliest_input or message
        # 纯附件路径输入没有可总结的文字：跳过 LLM，保留派生兜底标题（文件名）
        text_input = _title_source_text(title_source)
        summarized = ""
        if text_input:
            summarized = await run_sync(_summarize_conversation_title, title_source)
        if summarized:
            # 悬停原文：去掉附件路径，纯路径输入没有可读信息，改用总结出的标题
            await run_sync(
                _sessions().store.set_title,
                conversation_id,
                summarized,
                text_input or summarized,
            )

    return JSONResponse(status_code=202, content={"ok": True, "data": result})


@router.post("/{conversation_id}/interrupt")
async def interrupt_conversation(conversation_id: str, request: Request) -> Any:
    """中断当前任务（不退出服务）。"""

    deny = _guard(request)
    if deny:
        return deny
    entry = await run_sync(_sessions().get_or_create, conversation_id)
    if entry is None:
        return error("NOT_FOUND", "会话不存在", status=404)
    result = await run_sync(entry.runtime.interrupt)
    return ok(result)


@router.post("/{conversation_id}/answer")
async def answer_question(conversation_id: str, request: Request) -> Any:
    """提交 AskUserQuestion 的回答。"""

    deny = _guard(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    request_id = str(body.get("request_id") or "")
    answer = str(body.get("answer") or "")
    if not request_id:
        return error("MISSING_REQUEST_ID", "缺少 request_id", status=400)

    submitted = await run_sync(_sessions().submit_answer, conversation_id, request_id, answer)
    if not submitted:
        return error("NOT_PENDING", "该问题已失效或不存在", status=404)
    await run_sync(
        _sessions().store.append_message,
        conversation_id,
        {"role": "user", "content": answer, "ts": _now_iso(), "type": "answer"},
    )
    return ok({"submitted": True, "request_id": request_id})


@router.post("/{conversation_id}/command")
async def run_command(conversation_id: str, request: Request) -> Any:
    """执行斜杠命令（结构化返回 + 事件流并行）。"""

    deny = _guard(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    command = str(body.get("command") or "")
    argument = str(body.get("argument") or "")
    if not command:
        return error("MISSING_COMMAND", "缺少 command", status=400)

    entry = await run_sync(_sessions().get_or_create, conversation_id)
    if entry is None:
        return error("NOT_FOUND", "会话不存在", status=404)

    # 斜杠命令也是用户输入：先把「刚刚敲的命令」作为用户消息展示并落盘，
    # 避免界面只弹出命令结果、看不到自己发了什么。
    display = (command + (" " + argument.strip() if argument.strip() else "")).strip()
    cmd_ts = _now_iso()
    entry.event_bus.push(
        "user_message",
        {"content": display, "type": "command", "command": command, "ts": cmd_ts},
    )
    await run_sync(
        _sessions().store.append_message,
        conversation_id,
        {"role": "user", "type": "command", "content": display, "command": command, "ts": cmd_ts},
    )

    entry.event_bus.push("progress", {"phase": "command_start", "command": command})
    result = await run_sync(
        deps.commands.execute,
        command,
        argument,
        {"runtime": entry.runtime, "conversation_id": conversation_id},
    )
    entry.event_bus.push(
        "progress",
        {"phase": "command_end", "command": command, "ok": bool(result.get("ok"))},
    )
    # 把命令执行结果作为 info 事件推给前端（同时落事件日志，刷新后仍可见）。
    # 带上 command / command_ts：前端据此为每条命令单独建一个回合，
    # 让结果紧跟在它自己的用户气泡后面，而不是堆到最早那次命令的位置。
    result_text = str(result.get("text") or result.get("summary") or "").strip()
    if result_text:
        entry.event_bus.push(
            "info",
            {
                "text": result_text,
                "level": "info" if result.get("ok") else "error",
                "command": display,
                "command_ts": cmd_ts,
            },
        )
    await run_sync(
        _sessions().store.append_message,
        conversation_id,
        {
            "role": "system",
            "type": "command_result",
            "content": result.get("text") or result.get("summary") or "",
            "command": command,
            "ts": _now_iso(),
        },
    )
    return ok(result)


@router.post("/{conversation_id}/artifacts/remove")
async def remove_artifacts(conversation_id: str, request: Request) -> Any:
    """移除产物记录（单条：body.path；批量：body.all=true）。不删除磁盘文件。"""

    deny = _guard(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    all_items = bool(body.get("all"))
    path = str(body.get("path") or "")
    if not all_items and not path:
        return error("MISSING_PATH", "缺少 path 或 all=true", status=400)
    result = await run_sync(_sessions().remove_artifacts, conversation_id, path, all_items)
    if result is None:
        return error("NOT_FOUND", "会话不存在", status=404)
    return ok({"count": result.get("count", 0)})


@router.get("/{conversation_id}/events")
async def conversation_events(conversation_id: str, request: Request, after_seq: int = 0) -> Any:
    """拉取事件历史（断线补齐）。"""

    deny = _guard(request)
    if deny:
        return deny
    events = await run_sync(_sessions().events_after, conversation_id, int(after_seq or 0))
    last_seq = await run_sync(_sessions().last_seq, conversation_id)
    return ok({"events": events, "last_seq": last_seq})


@router.get("/{conversation_id}/tokens")
async def conversation_tokens(conversation_id: str, request: Request) -> Any:
    """该会话 token 统计（实时 + 累计）。"""

    deny = _guard(request)
    if deny:
        return deny
    record = await run_sync(_sessions().store.get, conversation_id)
    if record is None:
        return error("NOT_FOUND", "会话不存在", status=404)
    entry = await run_sync(_sessions().get_or_create, conversation_id)
    live: Dict[str, Any] = {}
    if entry is not None and entry.runtime.query_loop is not None:
        loop = entry.runtime.query_loop
        live = {
            "prompt_cache_hit": int(getattr(loop, "prompt_cache_hit", 0) or 0),
            "prompt_cache_miss": int(getattr(loop, "prompt_cache_miss", 0) or 0),
            "completion": int(getattr(loop, "completion_tokens", 0) or 0),
        }
    return ok({"accumulated": record.get("tokens") or {}, "live": live})


@router.post("/{conversation_id}/export")
async def export_conversation(conversation_id: str, request: Request) -> Any:
    """导出会话为 Markdown 文件，返回文件路径。"""

    deny = _guard(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    fmt = str(body.get("format") or "md").lower()
    record = await run_sync(_sessions().store.get, conversation_id)
    if record is None:
        return error("NOT_FOUND", "会话不存在", status=404)

    path = await run_sync(_write_export, record, fmt)
    return ok({"path": path, "format": fmt})


def _write_export(record: Dict[str, Any], fmt: str) -> str:
    """把对话记录写成 Markdown 文件，返回绝对路径。"""

    from pathlib import Path

    out_dir = conversations_dir()
    file_path = Path(out_dir) / f"{record.get('id')}_export.md"
    lines: List[str] = [
        f"# {record.get('title') or '会话导出'}",
        "",
        f"- 会话 ID: {record.get('id')}",
        f"- 创建时间: {record.get('created_at')}",
        f"- 最后更新: {record.get('updated_at')}",
        "",
        "## 消息记录",
        "",
    ]
    for message in record.get("messages") or []:
        role = message.get("role") or message.get("type") or "user"
        content = message.get("content") or ""
        lines.append(f"### {role} ({message.get('ts') or ''})")
        lines.append("")
        lines.append(str(content))
        lines.append("")
    file_path.write_text("\n".join(lines), encoding="utf-8")
    return str(file_path).replace("\\", "/")


def _summarize_conversation_title(user_input: str) -> str:
    """调用 LLM 把用户的第一条需求总结为简短的会话标题（DeepSeek 风格）。

    返回空字符串表示未生成（调用方保留「原文截断」的兜底标题）。
    """

    text = str(user_input or "").strip()
    if not text or text.startswith("/"):
        return ""
    try:
        from ..storage.conversation_store import _strip_path_tokens

        content = _strip_path_tokens(text) or text
    except Exception:  # noqa: BLE001
        content = text
    prompt = (
        "请根据下面这段用户需求，生成一个简短的会话标题。\n"
        "要求：\n"
        "1. 概括需求的核心主题，不要照抄原文\n"
        "2. 长度 6~14 个字，中文为主，可混英文单词\n"
        "3. 不要标点、不要引号，只输出标题本身\n"
        "4. 不要解释，不要输出多余内容\n\n"
        "用户需求：\n"
        f"{content[:2000]}"
    )
    try:
        from ...query.chat_llm import simple_chat

        # 标题只需要几十个字：强制关闭思考（否则思考模型会把 max_tokens 耗在思考上）
        raw = simple_chat(
            prompt,
            temperature=0.2,
            max_tokens=128,
            timeout=60,
            extra_body_override={"thinking": {"type": "disabled"}},
        )
    except Exception:  # noqa: BLE001
        return ""
    return _clean_generated_title(raw)


def _title_source_text(message: str) -> str:
    """标题悬停原文：去掉附件路径 token；纯路径输入返回空串（交由调用方兜底）。"""

    try:
        from ..storage.conversation_store import _strip_path_tokens
    except Exception:  # noqa: BLE001
        return str(message or "").strip()
    return _strip_path_tokens(str(message or ""))


def _clean_generated_title(raw: str) -> str:
    """清洗 LLM 输出的标题：取首行、去引号/前缀/句读，限长 30 字。"""

    text = str(raw or "").strip()
    if not text:
        return ""
    for line in text.splitlines():
        if line.strip():
            text = line.strip()
            break
    text = text.strip('"\'“”‘’「」《》()（）【】').strip()
    for prefix in ("会话标题：", "会话标题:", "标题：", "标题:"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    text = text.strip('。.，,；;：:')
    return text[:30]


def _now_iso() -> str:
    import time

    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
