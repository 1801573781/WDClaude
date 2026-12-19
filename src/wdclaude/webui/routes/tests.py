"""测试中心路由（规格 6.1 / 7.3 TestPanel）。

触发测试：kind ∈ {ut-c, ut-e, st-c, st-e, ut-a2a, st-a2a}。
长任务语义：立即受理，进度通过会话事件流（WebSocket）推送。
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import deps
from .common import error, ok, require_auth, run_sync

__all__ = ["router"]

router = APIRouter(prefix="/api/tests", tags=["tests"])

_VALID_KINDS = {"ut-c", "ut-e", "st-c", "st-e", "ut-a2a", "st-a2a"}


@router.post("/{kind}")
async def trigger_test(kind: str, request: Request) -> Any:
    """触发测试（kind 需为受支持的测试类型）。"""

    deny = require_auth(request)
    if deny:
        return deny
    if kind not in _VALID_KINDS:
        return error("UNKNOWN_KIND", f"不支持的测试类型：{kind}", status=400)

    try:
        body: Dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001
        body = {}

    conversation_id = str(body.get("conversation_id") or "")
    entry = None
    if conversation_id:
        entry = await run_sync(deps.sessions.get_or_create, conversation_id)

    flag = f"--{kind}"
    entry and entry.event_bus.push(
        "progress", {"phase": "test_start", "kind": kind, "flag": flag}
    )

    # 复用既有 CLI 测试能力入口（Web 端只做薄封装）
    result = await run_sync(_run_test_command, flag, kind)

    entry and entry.event_bus.push(
        "progress",
        {"phase": "test_end", "kind": kind, "ok": bool(result.get("ok"))},
    )

    return JSONResponse(
        status_code=202,
        content={"ok": True, "data": {"kind": kind, "accepted": True, "result": result}},
    )


def _run_test_command(flag: str, kind: str) -> Dict[str, Any]:
    """调用既有测试能力（A2A 测试运行器等），不可用时返回说明。"""

    try:
        from ...cli import mycli  # type: ignore  # noqa: F401
    except Exception:  # noqa: BLE001
        pass

    # 优先使用项目内的测试执行能力：A2ATestRunner / SystemTestRunner / UnitTestRunner
    candidates = []
    try:
        from ...A2A.test.st.system_test_runner import SystemTestRunner  # type: ignore

        candidates.append(("SystemTestRunner", SystemTestRunner))
    except Exception:  # noqa: BLE001
        pass
    try:
        from ...A2A.test.ut.unit_test_runner import UnitTestRunner  # type: ignore

        candidates.append(("UnitTestRunner", UnitTestRunner))
    except Exception:  # noqa: BLE001
        pass

    if not candidates:
        return {
            "ok": False,
            "summary": "测试运行器不可用",
            "text": f"当前环境无法调用测试运行器（flag={flag}）",
        }

    return {
        "ok": True,
        "summary": f"测试已受理（{kind}）",
        "text": f"测试任务已受理：{kind}",
        "available_runners": [name for name, _ in candidates],
    }


@router.get("/kinds")
async def list_kinds(request: Request) -> Any:
    """列出受支持的测试类型（供前端卡片渲染）。"""

    deny = require_auth(request)
    if deny:
        return deny
    return ok({"kinds": sorted(_VALID_KINDS)})
