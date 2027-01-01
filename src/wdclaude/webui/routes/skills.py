"""技能中心 REST 路由（薄层：鉴权 → 调 Service → 包装响应）。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Request

from ..routes import deps
from ..routes.common import error, ok, require_auth, require_settings

__all__ = ["router"]

router = APIRouter(prefix="/api/skills", tags=["skills"])

MAX_IMPORT_BYTES = 20 * 1024 * 1024 + 1024 * 64


def _service():
    return deps.skills


def _handle_exc(exc: Exception) -> Any:
    from ...skill_center.errors import SkillError

    if isinstance(exc, SkillError):
        return error(exc.code, exc.message, status=exc.status)
    return error("SKILL_ERROR", f"技能操作失败：{exc}", status=500)


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


@router.get("")
async def list_skills(
    request: Request,
    q: str = "",
    category: str = "",
    sort: str = "comprehensive",
    installed: str = "",
) -> Any:
    """技能清单（含分类统计）。"""

    deny = require_auth(request)
    if deny:
        return deny
    service = _service()
    if service is None:
        return error("SKILL_SERVICE_MISSING", "技能服务未初始化", status=500)
    try:
        installed_flag: Optional[bool] = _truthy(installed) if str(installed or "") != "" else None
        data = service.list_cards(q=q, category=category, sort=sort, installed=installed_flag)
    except Exception as exc:  # noqa: BLE001
        return _handle_exc(exc)
    return ok(data)


@router.get("/featured")
async def featured_skills(request: Request, limit: int = 4, offset: int = 0) -> Any:
    deny = require_auth(request)
    if deny:
        return deny
    service = _service()
    if service is None:
        return error("SKILL_SERVICE_MISSING", "技能服务未初始化", status=500)
    try:
        items = service.featured(limit=limit, offset=offset)
    except Exception as exc:  # noqa: BLE001
        return _handle_exc(exc)
    return ok({"items": [c.to_dict() for c in items]})


@router.post("/batch")
async def batch_skills(request: Request) -> Any:
    """批量启用/关闭/置顶/卸载。"""

    deny = require_auth(request)
    if deny:
        return deny
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    action = str((body or {}).get("action") or "").strip()
    names = (body or {}).get("names")
    if not action or not isinstance(names, list):
        return error("INVALID_FIELDS", "缺少 action 或 names", status=400)
    service = _service()
    if service is None:
        return error("SKILL_SERVICE_MISSING", "技能服务未初始化", status=500)
    if action == "delete":
        deny = require_settings(request)
        if deny:
            return deny
    try:
        results = service.batch(action, names)
    except Exception as exc:  # noqa: BLE001
        return _handle_exc(exc)
    return ok({"results": results})


@router.post("/import")
async def import_skill(request: Request, filename: str = "", overwrite: str = "") -> Any:
    """导入 zip 技能包（请求体为原始二进制）。"""

    deny = require_settings(request)
    if deny:
        return deny
    try:
        data = await request.body()
    except Exception as exc:  # noqa: BLE001
        return error("READ_FAILED", f"读取上传内容失败：{exc}", status=400)
    if not data:
        return error("EMPTY_FILE", "上传内容为空", status=400)
    if len(data) > MAX_IMPORT_BYTES:
        return error("PACKAGE_TOO_LARGE", "技能包超过上限（20 MB）", status=413)
    service = _service()
    if service is None:
        return error("SKILL_SERVICE_MISSING", "技能服务未初始化", status=500)
    try:
        cards = service.import_zip(data, filename=filename, overwrite=_truthy(overwrite))
    except Exception as exc:  # noqa: BLE001
        return _handle_exc(exc)
    return ok({"imported": [c.to_dict() for c in cards]})


@router.get("/{name:path}")
async def skill_detail(request: Request, name: str) -> Any:
    deny = require_auth(request)
    if deny:
        return deny
    service = _service()
    if service is None:
        return error("SKILL_SERVICE_MISSING", "技能服务未初始化", status=500)
    try:
        detail = service.detail(name)
    except Exception as exc:  # noqa: BLE001
        return _handle_exc(exc)
    return ok({"skill": detail.to_dict()})


@router.post("")
async def create_skill(request: Request) -> Any:
    deny = require_settings(request)
    if deny:
        return deny
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    body = body if isinstance(body, dict) else {}
    service = _service()
    if service is None:
        return error("SKILL_SERVICE_MISSING", "技能服务未初始化", status=500)
    try:
        card = service.create(
            name=str(body.get("name") or ""),
            description=str(body.get("description") or ""),
            icon=str(body.get("icon") or ""),
            category=str(body.get("category") or ""),
            instruction=str(body.get("instruction") or ""),
        )
    except Exception as exc:  # noqa: BLE001
        return _handle_exc(exc)
    return ok({"skill": card.to_dict()})


@router.post("/{name:path}/state")
async def set_skill_state(request: Request, name: str) -> Any:
    deny = require_auth(request)
    if deny:
        return deny
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    body = body if isinstance(body, dict) else {}
    enabled = body.get("enabled") if "enabled" in body else None
    pinned = body.get("pinned") if "pinned" in body else None
    service = _service()
    if service is None:
        return error("SKILL_SERVICE_MISSING", "技能服务未初始化", status=500)
    try:
        card = service.set_state(
            name,
            enabled=None if enabled is None else bool(enabled),
            pinned=None if pinned is None else bool(pinned),
        )
    except Exception as exc:  # noqa: BLE001
        return _handle_exc(exc)
    return ok({"skill": card.to_dict()})


@router.post("/{name:path}/use")
async def use_skill(request: Request, name: str) -> Any:
    deny = require_auth(request)
    if deny:
        return deny
    service = _service()
    if service is None:
        return error("SKILL_SERVICE_MISSING", "技能服务未初始化", status=500)
    try:
        card = service.record_use(name)
    except Exception as exc:  # noqa: BLE001
        return _handle_exc(exc)
    return ok({"skill": card.to_dict()})


@router.delete("/{name:path}")
async def delete_skill(request: Request, name: str) -> Any:
    deny = require_settings(request)
    if deny:
        return deny
    service = _service()
    if service is None:
        return error("SKILL_SERVICE_MISSING", "技能服务未初始化", status=500)
    try:
        service.delete(name)
    except Exception as exc:  # noqa: BLE001
        return _handle_exc(exc)
    return ok({"deleted": True, "name": name})
