"""WebSocket 端点（规格 6.2）。

路径：``/ws/conversations/{id}``
- 连接后下发 ``hello``（含 status、last_seq、会话摘要）
- 客户端可发 ``attach``（after_seq 补齐）、``ping``、``interrupt``、``answer``
- 单工推送为主；心跳 20s
- 未登录握手直接拒绝（关闭码 1008）
"""

from __future__ import annotations

import asyncio
import json
import queue
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..adapters import ask_user_bridge
from ..routes import deps

__all__ = ["router", "ws_endpoint"]

router = APIRouter(tags=["ws"])

HEARTBEAT_SECONDS = 20


@router.websocket("/ws/conversations/{conversation_id}")
async def ws_endpoint(websocket: WebSocket, conversation_id: str) -> None:
    """会话事件流 WebSocket。"""

    role = websocket.scope.get("type")
    if role != "websocket":  # pragma: no cover - 防御性
        await websocket.close()
        return

    # ===== 鉴权：未登录直接拒绝握手 =====
    auth = deps.auth
    if auth is not None:
        headers = dict(websocket.headers)
        cookies = dict(websocket.cookies or {})
        token = auth.extract_token(headers, cookies)
        if not token or not auth.is_valid(token):
            await websocket.close(code=1008)
            return
        # 需求 6：未设置 code_project/workspace 时不允许建立会话事件流
        from ...utility.dir_settings import settings_store

        if not settings_store.is_ready(auth.username_of(token)):
            await websocket.close(code=1008)
            return

    await websocket.accept()

    sessions = deps.sessions
    entry = await asyncio.to_thread(sessions.get_or_create, conversation_id)
    if entry is None:
        await websocket.send_json(
            {"type": "error", "payload": {"code": "NOT_FOUND", "message": "会话不存在"}}
        )
        await websocket.close(code=1008)
        return

    record = await asyncio.to_thread(sessions.store.get, conversation_id) or {}
    await websocket.send_json(
        {
            "type": "hello",
            "conversation_id": conversation_id,
            "last_seq": sessions.last_seq(conversation_id),
            "status": entry.runtime.status,
            "conversation": {
                "id": record.get("id"),
                "title": record.get("title"),
                "created_at": record.get("created_at"),
            },
            "ts": _now_iso(),
        }
    )

    subscriber = entry.event_bus.subscribe()
    closed = False

    # 刷新/重连后补发仍待回答的问题：ask_user 事件在断开期间推送过也不会丢
    try:
        bridge = ask_user_bridge.get_default_bridge()
        bridge.resend_pending(
            conversation_id,
            emitter=lambda event_type, payload: entry.event_bus.push(event_type, payload),
        )
    except Exception:  # noqa: BLE001
        pass

    async def _sender() -> None:
        """把事件总线队列中的事件下发给客户端（非阻塞轮询，避免占用线程池）。"""

        last_ping = time.time()
        while not closed:
            try:
                event = subscriber.get_nowait()
            except queue.Empty:
                event = None

            if event is not None:
                try:
                    await websocket.send_json(event)
                except Exception:  # noqa: BLE001
                    return
                continue

            await asyncio.sleep(0.1)

            if time.time() - last_ping >= HEARTBEAT_SECONDS:
                last_ping = time.time()
                try:
                    await websocket.send_json({"type": "ping", "ts": _now_iso()})
                except Exception:  # noqa: BLE001
                    return

    sender_task = asyncio.create_task(_sender())

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                message: Dict[str, Any] = json.loads(raw)
            except ValueError:
                message = {"type": raw.strip()}

            await _handle_client_message(websocket, entry, message, sessions)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        closed = True
        sender_task.cancel()
        try:
            await sender_task
        except asyncio.CancelledError:  # noqa: PERF203 - 任务取消需静默
            pass
        except Exception:  # noqa: BLE001
            pass
        entry.event_bus.unsubscribe(subscriber)


async def _handle_client_message(
    websocket: WebSocket, entry: Any, message: Dict[str, Any], sessions: Any = None
) -> None:
    """处理客户端上行消息。"""

    msg_type = str(message.get("type") or "").strip()
    payload = message.get("payload") or {}

    if msg_type == "ping":
        await websocket.send_json({"type": "pong", "ts": _now_iso()})
        return

    if msg_type == "attach":
        after_seq = int(message.get("after_seq") or payload.get("after_seq") or 0)
        if sessions is not None:
            events = await asyncio.to_thread(sessions.events_after, entry.conversation_id, after_seq)
            last_seq = await asyncio.to_thread(sessions.last_seq, entry.conversation_id)
        else:
            events = entry.event_bus.history(after_seq)
            last_seq = entry.event_bus.last_seq
        await websocket.send_json(
            {"type": "replay", "after_seq": after_seq, "events": events, "last_seq": last_seq}
        )
        return

    if msg_type == "interrupt":
        await asyncio.to_thread(entry.runtime.interrupt)
        return

    if msg_type == "answer":
        request_id = str(message.get("request_id") or payload.get("request_id") or "")
        answer = str(message.get("answer") or payload.get("answer") or "")
        bridge = ask_user_bridge.get_default_bridge()
        if sessions is not None:
            # 统一走 SessionManager：唤醒等待 + 推送 answer_ack 事件（持久化）
            ok = await asyncio.to_thread(
                sessions.submit_answer, entry.conversation_id, request_id, answer
            )
        else:
            ok = await asyncio.to_thread(bridge.submit, request_id, answer)
        if ok and sessions is not None:
            try:
                await asyncio.to_thread(
                    _record_answer,
                    sessions,
                    entry.conversation_id,
                    request_id,
                    answer,
                )
            except Exception:  # noqa: BLE001
                pass
        await websocket.send_json(
            {"type": "answer_ack", "request_id": request_id, "ok": bool(ok), "ts": _now_iso()}
        )
        return

    await websocket.send_json(
        {"type": "error", "payload": {"code": "UNKNOWN_MESSAGE", "message": f"未知消息类型：{msg_type}"}}
    )


def _record_answer(sessions: Any, conversation_id: str, request_id: str, answer: str) -> None:
    """把用户对提问的回答追加进对话消息记录（与 REST /answer 行为一致）。"""

    sessions.store.append_message(
        conversation_id,
        {
            "role": "user",
            "content": answer,
            "ts": _now_iso(),
            "type": "answer",
            "request_id": request_id,
        },
    )


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
