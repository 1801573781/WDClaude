"""历史会话续接：把事件日志重建为可注入 api_messages 的对话上下文。

背景：Web 会话的显示历史来自 events 日志，但 QueryLoop 的 ``api_messages`` 是
内存态——服务重启或会话不在内存后，接口上「有历史」，模型却「没历史」。
有了本模块，在重新加载历史会话时按事件日志把对话重建为 user/assistant 轮次，
在下次执行前注入 ``api_messages``，实现「选历史会话即续前缘」。

约束（对应系统提示词红线）：
- 只生成 ``role=user`` / ``role=assistant`` 消息，**严禁**在中间插入 system 角色。
- 只取事件日志里的事实内容（user_message、llm_text、done、工具/错误摘要），
  不虚构 LLM 没说过的话。
- 控制体量：保留最近若干轮 + 总字符上限，单条内容超长时截断。
"""

from __future__ import annotations

from typing import Any, Dict, List

__all__ = ["rebuild_history_messages"]

_MAX_TURNS = 20
_MAX_TOTAL_CHARS = 60000
_MAX_ITEM_CHARS = 6000


def _truncate(text: str, limit: int) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（内容过长，已截断）"


def _compose_assistant(block: Dict[str, Any]) -> str:
    """把一个 turn 内的 LLM 文本 + 工具/完成/错误摘要拼成 assistant 消息。"""

    parts: List[str] = []
    text = "\n".join(t for t in block["texts"] if str(t).strip()).strip()
    if text:
        parts.append(text)
    if block["tools"]:
        parts.append(f"[历史工具调用] {', '.join(block['tools'])}")
    # 兜底文案（引擎未输出 done 时自动补的「任务完成」）不写入历史，
    # 避免把「没有完成确认」伪造为已完成；真实 done 文案才记录
    done_text = block["done"].strip()
    if done_text and done_text != "任务完成":
        parts.append(f"[任务完成] {done_text}")
    if block["errors"]:
        parts.append(f"[错误] {'; '.join(block['errors'])[:300]}")
    return "\n".join(parts)


def rebuild_history_messages(
    events: List[Dict[str, Any]] | None,
    max_turns: int = _MAX_TURNS,
    max_chars: int = _MAX_TOTAL_CHARS,
) -> List[Dict[str, str]]:
    """把事件日志重建为 ``api_messages`` 可用的历史消息列表。

    事件按 ``turn_start`` 切分为「用户提问 → 助手答复」的对话轮次：

    - user：``turn_start.payload.user_message``
    - assistant：该轮所有 ``llm_text`` 拼接 + 工具调用/完成/错误摘要

    从最新一轮往前累计，达到 ``max_turns`` 或 ``max_chars`` 后停止（保留最近对话）。
    返回值按时间正序，可直接 append 到 ``LLMAPIMessage.api_messages``。
    """

    # 若曾执行过 /new session（记录了 session_reset 边界事件），只重建最近一次
    # 重置之后的事件，保证「模型上下文已重置」在重启后依然成立；界面历史不受影响
    events_list = list(events or [])
    cut = 0
    for idx, event in enumerate(events_list):
        if isinstance(event, dict) and str(event.get("type") or "") == "session_reset":
            cut = idx + 1
    events = events_list[cut:]

    blocks: List[Dict[str, Any]] = []
    current: Dict[str, Any] | None = None

    for event in events or []:
        if not isinstance(event, dict):
            continue
        event_type = str(event.get("type") or "")
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}

        if event_type == "turn_start":
            current = {
                "user": str(payload.get("user_message") or ""),
                "texts": [],
                "tools": [],
                "done": "",
                "errors": [],
            }
            blocks.append(current)
        elif event_type == "llm_text" and current is not None:
            text = str(payload.get("text") or "")
            if text.strip():
                current["texts"].append(text)
        elif event_type == "tool_call" and current is not None:
            name = str(payload.get("tool") or "").strip()
            if name and name not in current["tools"]:
                current["tools"].append(name)
        elif event_type == "done" and current is not None:
            current["done"] = str(payload.get("message") or "")
        elif event_type == "error" and current is not None:
            message = str(payload.get("message") or "").strip()
            if message:
                current["errors"].append(message)

    # 只保留真正有用户提问的轮次
    blocks = [b for b in blocks if str(b["user"]).strip()]
    if not blocks:
        return []

    # 从最新往前累计，控制总长度与轮数
    selected: List[tuple[Dict[str, Any], str]] = []
    total_chars = 0
    for block in reversed(blocks):
        assistant = _compose_assistant(block)
        cost = len(str(block["user"])) + len(assistant)
        if selected and total_chars + cost > max_chars:
            break
        selected.append((block, assistant))
        total_chars += cost
        if len(selected) >= max(1, int(max_turns or _MAX_TURNS)):
            break
    selected.reverse()

    messages: List[Dict[str, str]] = []
    for block, assistant in selected:
        messages.append(
            {
                "role": "user",
                "content": _truncate(str(block["user"]), _MAX_ITEM_CHARS),
            }
        )
        if assistant.strip():
            messages.append(
                {
                    "role": "assistant",
                    "content": _truncate(assistant, _MAX_ITEM_CHARS),
                }
            )
    return messages
