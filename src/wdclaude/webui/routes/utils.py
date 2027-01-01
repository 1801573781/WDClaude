"""工具类路由：health、版本、命令清单、技能清单、脱敏配置（规格 6.1）。"""

from __future__ import annotations

import time
from typing import Any, Dict, List

from fastapi import APIRouter, Request

from . import deps
from .common import error, ok

__all__ = ["router"]

router = APIRouter(prefix="/api", tags=["utils"])

_SENSITIVE_KEYS = {"api_key", "apikey", "secret", "password", "token", "access_key"}


@router.get("/health")
async def health() -> Any:
    """服务状态、版本、当前全局串行闸门占用情况。"""

    snapshot: Dict[str, Any] = {}
    if deps.sessions is not None:
        try:
            snapshot = deps.sessions.status_snapshot()
        except Exception:  # noqa: BLE001
            snapshot = {}
    return ok(
        {
            "status": "ok",
            "version": deps.version,
            "started_at": deps.started_at,
            "uptime_seconds": _uptime(),
            **snapshot,
        }
    )


@router.get("/utils/commands")
async def list_commands() -> Any:
    """斜杠命令清单（扫描 .wdclaude/commands 的 .md 命令 + 全部内置命令）。"""

    names: List[str] = []
    try:
        from ...command.scanner import CommandScanner
        from ...paths import paths as _paths

        scanner = CommandScanner(_paths.code_project)
        scanned = scanner.scan()
        names = list(scanned.list_command_names())
    except Exception:  # noqa: BLE001
        names = []
    try:
        from ...command.builtin import BUILTIN_COMMAND_NAMES
    except Exception:  # noqa: BLE001
        BUILTIN_COMMAND_NAMES = [  # type: ignore
            "/new session", "/mem", "/bug", "/cs", "/tokens", "/help",
            "/init", "/computer", "/test", "/proj_root", "/t", "/ss",
            "/save", "/h2m", "/cls", "/opsx", "/quit", "/exit",
        ]
    extras: List[str] = []
    try:
        from ...command.builtin import subcommand_names

        extras = list(subcommand_names())
    except Exception:  # noqa: BLE001
        extras = []
    merged: List[str] = []
    for name in list(BUILTIN_COMMAND_NAMES) + list(names) + extras:
        if name and name not in merged:
            merged.append(name)
    return ok({"commands": merged, "registered": names, "total": len(merged)})


@router.get("/utils/skills")
async def list_skills() -> Any:
    """已安装技能清单（兼容别名：委托技能服务，返回旧结构）。"""

    skills: List[Dict[str, Any]] = []
    try:
        service = deps.skills
        if service is None:
            from ...skill_center import factory as skill_factory

            service = skill_factory.get_service()
        if service is not None:
            data = service.list_cards()
            for card in data.get("skills") or []:
                skills.append(
                    {
                        "name": card.get("name", ""),
                        "description": card.get("description", ""),
                        "summary": card.get("summary", ""),
                        "path": card.get("path", ""),
                        "file": card.get("file", ""),
                        "enabled": card.get("enabled", True),
                        "source": card.get("source", ""),
                        "metadata": {
                            "name": card.get("name", ""),
                            "description": card.get("description", ""),
                            "category": card.get("category", ""),
                            "icon": card.get("icon", ""),
                        },
                    }
                )
            return ok({"skills": skills, "total": len(skills)})
    except Exception:  # noqa: BLE001
        skills = []
    # 服务不可用时回退到加载器（只读兜底）
    try:
        from ...utility.skill_loader import get_skill_loader  # type: ignore

        loader = get_skill_loader()
        for meta in loader.get_metadata() or []:
            skills.append(
                {
                    "name": meta.get("name", ""),
                    "description": meta.get("description", ""),
                    "path": meta.get("path", ""),
                    "file": meta.get("file", ""),
                    "metadata": meta,
                }
            )
    except Exception:  # noqa: BLE001
        skills = []
    return ok({"skills": skills, "total": len(skills)})


@router.post("/utils/skills/delete")
async def delete_skill(request: Request) -> Any:
    """删除指定技能目录（兼容别名：委托技能服务，仅允许删除项目技能）。"""

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    name = str((body or {}).get("name") or "").strip()
    if not name:
        return error("MISSING_NAME", "缺少技能名称", status=400)
    service = deps.skills
    if service is None:
        try:
            from ...skill_center import factory as skill_factory

            service = skill_factory.get_service()
        except Exception:  # noqa: BLE001
            service = None
    if service is not None:
        try:
            service.delete(name)
            return ok({"deleted": True, "name": name})
        except Exception as exc:  # noqa: BLE001
            from ...skill_center.errors import SkillError

            if isinstance(exc, SkillError):
                code = "NOT_FOUND" if exc.code == "SKILL_NOT_FOUND" else exc.code
                return error(code, exc.message, status=exc.status)
            return error("DELETE_ERROR", f"删除失败：{exc}", status=500)
    try:
        from ...utility.skill_loader import get_skill_loader  # type: ignore

        deleted = get_skill_loader().delete_skill(name)
    except Exception as exc:  # noqa: BLE001
        return error("DELETE_ERROR", f"删除失败：{exc}", status=500)
    if not deleted:
        return error("NOT_FOUND", f"技能不存在或无法删除：{name}", status=404)
    return ok({"deleted": True, "name": name})


@router.get("/system/stats")
async def system_stats() -> Any:
    """代码统计（等价 /cs）。"""

    try:
        from ...cli.code_statistics import code_statistics  # type: ignore

        data = code_statistics(str(deps.projects.project_root)) if deps.projects else code_statistics()
    except Exception as exc:  # noqa: BLE001
        return error("STATS_ERROR", f"代码统计失败：{exc}", status=500)
    return ok({"stats": data})


@router.get("/utils/config")
async def get_config() -> Any:
    """配置（脱敏：api_key 全部掩码）。"""

    try:
        from ...utility.config_loader import global_cfg  # type: ignore

        raw = _cfg_to_dict(global_cfg)
    except Exception as exc:  # noqa: BLE001
        return error("CONFIG_ERROR", f"读取配置失败：{exc}", status=500)
    return ok({"config": _mask(raw)})


def _cfg_to_dict(obj: Any, depth: int = 3) -> Any:
    """把 SimpleNamespace 递归转成 dict（限制深度）。"""

    if depth <= 0:
        return str(obj)
    if isinstance(obj, dict):
        return {k: _cfg_to_dict(v, depth - 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_cfg_to_dict(v, depth - 1) for v in obj]
    if hasattr(obj, "__dict__"):
        return {
            k: _cfg_to_dict(v, depth - 1)
            for k, v in vars(obj).items()
            if not k.startswith("_")
        }
    return obj


def _mask(value: Any) -> Any:
    """密钥掩码：不返回 api_key 明文。"""

    if isinstance(value, dict):
        masked: Dict[str, Any] = {}
        for key, item in value.items():
            if any(s in str(key).lower() for s in _SENSITIVE_KEYS):
                masked[key] = "***"
            else:
                masked[key] = _mask(item)
        return masked
    if isinstance(value, list):
        return [_mask(v) for v in value]
    return value


def _uptime() -> int:
    started_at = deps.started_at
    if not started_at:
        return 0
    try:
        parsed = time.mktime(time.strptime(started_at, "%Y-%m-%dT%H:%M:%SZ"))
    except (ValueError, OverflowError):
        return 0
    return max(0, int(time.time() - parsed))
