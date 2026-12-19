"""Bug 库路由（规格 6.1 / 7.3 BugPanel）。"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request

from . import deps
from .common import error, ok, require_auth, run_sync

__all__ = ["router"]

router = APIRouter(prefix="/api/bugs", tags=["bugs"])


def _bug_base() -> Any:
    try:
        from ...memory_ex.bug_base.bug_base import BugBase  # type: ignore

        return BugBase()
    except Exception:  # noqa: BLE001
        return None


@router.get("/stats")
async def bug_stats(request: Request) -> Any:
    """Bug 库统计。"""

    deny = require_auth(request)
    if deny:
        return deny
    base = await run_sync(_bug_base)
    if base is None:
        return error("UNAVAILABLE", "Bug 库不可用", status=503)
    fn = getattr(base, "get_stats", None)
    stats = await run_sync(fn) if callable(fn) else {}
    return ok(stats if isinstance(stats, dict) else {"data": stats})


@router.get("")
async def bug_list(request: Request, limit: int = 100) -> Any:
    """Bug 记录列表。"""

    deny = require_auth(request)
    if deny:
        return deny
    base = await run_sync(_bug_base)
    if base is None:
        return error("UNAVAILABLE", "Bug 库不可用", status=503)
    items: Any = []
    for name in ("list_bugs", "get_all", "list_records", "list"):
        fn = getattr(base, name, None)
        if callable(fn):
            try:
                items = await run_sync(fn)
            except Exception:  # noqa: BLE001
                items = []
            break
    if isinstance(items, list):
        items = items[: int(limit or 100)]
    return ok({"items": items})


@router.post("/recall")
async def bug_recall(request: Request) -> Any:
    """Bug 召回测试。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    query = str(body.get("query") or "")
    base = await run_sync(_bug_base)
    if base is None:
        return error("UNAVAILABLE", "Bug 库不可用", status=503)
    fn = getattr(base, "retrieve", None)
    if not callable(fn):
        return error("UNSUPPORTED", "Bug 库不支持召回", status=400)
    result = await run_sync(fn, query)
    return ok(result if isinstance(result, dict) else {"result": repr(result)})


@router.post("/{action}")
async def bug_action(action: str, request: Request) -> Any:
    """Bug 操作：ext（提取）/ rm（清除）。"""

    deny = require_auth(request)
    if deny:
        return deny
    mapping = {"ext": "/bug ext", "extract": "/bug ext", "rm": "/bug rm", "remove": "/bug rm"}
    if action not in mapping:
        return error("UNKNOWN_ACTION", f"未知操作：{action}", status=400)
    result = await run_sync(deps.commands.execute, mapping[action], "")
    return ok(result)
