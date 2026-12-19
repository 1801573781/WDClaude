"""记忆面板路由（规格 6.1 / 7.3 MemoryPanel）。

复用既有记忆能力：``memory.stats()`` / 条目列表 / 召回测试 / 提取整理进化清除。
所有重活在线程池中执行，避免阻塞事件循环。
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request

from . import deps
from .common import error, ok, require_auth, run_sync

__all__ = ["router"]

router = APIRouter(prefix="/api/memory", tags=["memory"])


def _memory() -> Any:
    """取记忆实例（失败返回 None）。"""

    try:
        from ...memory_ex.factory import create_memory  # type: ignore
        from ...utility.config_loader import global_cfg  # type: ignore

        return create_memory(global_cfg)
    except Exception:  # noqa: BLE001
        return None


@router.get("/stats")
async def memory_stats(request: Request) -> Any:
    """记忆概览（等价 /mem show 的结构化数据）。"""

    deny = require_auth(request)
    if deny:
        return deny
    memory = await run_sync(_memory)
    if memory is None:
        return error("UNAVAILABLE", "记忆模块不可用", status=503)
    stats = await run_sync(memory.stats)
    return ok(stats if isinstance(stats, dict) else {"data": stats})


@router.get("/entries")
async def memory_entries(request: Request, limit: int = 100) -> Any:
    """记忆条目列表（Layer1 + raw 待提取）。"""

    deny = require_auth(request)
    if deny:
        return deny
    memory = await run_sync(_memory)
    if memory is None:
        return error("UNAVAILABLE", "记忆模块不可用", status=503)
    entries: Any = []
    for name in ("list_entries", "get_entries", "list_layer1"):
        fn = getattr(memory, name, None)
        if callable(fn):
            try:
                entries = await run_sync(fn)
            except Exception:  # noqa: BLE001
                entries = []
            break
    if isinstance(entries, list):
        entries = entries[: int(limit or 100)]
    return ok({"entries": entries})


@router.post("/recall")
async def memory_recall(request: Request) -> Any:
    """召回测试（等价 /mem rt）。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    query = str(body.get("query") or "")
    memory = await run_sync(_memory)
    if memory is None:
        return error("UNAVAILABLE", "记忆模块不可用", status=503)
    fn = getattr(memory, "retrieve_detailed", None) or getattr(memory, "retrieve", None)
    if not callable(fn):
        return error("UNSUPPORTED", "当前后端不支持召回测试", status=400)
    result = await run_sync(fn, query)
    return ok(result if isinstance(result, dict) else {"result": repr(result)})


@router.post("/{action}")
async def memory_action(action: str, request: Request) -> Any:
    """记忆操作：extract / compaction / evolution / embedding / remove。"""

    deny = require_auth(request)
    if deny:
        return deny
    allowed = {"extract", "compaction", "evolution", "embedding", "remove"}
    if action not in allowed:
        return error("UNKNOWN_ACTION", f"未知操作：{action}", status=400)

    command_map = {
        "extract": "/mem extract",
        "compaction": "/mem compaction",
        "evolution": "/mem evolution",
        "embedding": "/mem embedding",
        "remove": "/mem remove",
    }
    result = await run_sync(deps.commands.execute, command_map[action], "")
    return ok(result)
