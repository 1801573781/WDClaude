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
from .common import error, ok, require_auth, run_sync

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

    # 记录用户消息到对话记录
    await run_sync(
        _sessions().store.append_message,
        conversation_id,
        {"role": "user", "content": message, "ts": _now_iso(), "type": "user"},
    )

    runtime = entry.runtime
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


def _now_iso() -> str:
    import time

    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
