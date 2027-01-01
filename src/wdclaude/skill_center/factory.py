"""技能服务工厂：按默认路径装配 SkillService，并注册缓存失效回调。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from .importer import SkillImporter
from .repository import SkillRepository
from .service import SkillService
from .state_store import SkillStateStore

_SERVICE: Optional[SkillService] = None
_LOCK = threading.RLock()


def _invalidate_skill_loader() -> None:
    """变更回调：让系统提示词用的 SkillLoader 元数据缓存失效。"""

    try:
        from wdclaude.utility.skill_loader import get_skill_loader

        holder = getattr(get_skill_loader, "_skill_loader", None)
        loader = holder or get_skill_loader()
        loader.invalidate_cache()
    except Exception:  # noqa: BLE001 - 加载器未初始化不影响技能服务
        pass


def _default_summary_provider(cards) -> None:
    """默认摘要实现：复用 utility.skill_summary（惰性导入，避免领域层依赖 LLM）。"""

    try:
        from wdclaude.utility.skill_summary import attach_skill_summaries

        pairs = [{"name": c.name, "description": c.description} for c in cards]
        enriched = attach_skill_summaries(pairs)
        by_name = {str(item.get("name") or ""): str(item.get("summary") or "") for item in enriched}
        for card in cards:
            card.summary = by_name.get(card.name, "")
    except Exception:  # noqa: BLE001 - LLM 不可用时保留空前缀（前端会回退到 description）
        for card in cards:
            if not card.summary:
                text = " ".join(str(card.description or "").split())
                card.summary = text[:20] + ("…" if len(text) > 20 else "")


def create_default_service(
    state_path: str = "",
    project_dir: str = "",
    builtin_dir: str = "",
    tmp_root: str = "",
    with_summary: bool = True,
) -> SkillService:
    """按默认路径装配 SkillService（测试可传临时目录完全隔离）。"""

    from wdclaude.paths import paths

    proj = Path(project_dir) if project_dir else paths.skills_dir
    builtin = Path(builtin_dir) if builtin_dir else paths.pkg_skills
    state_file = Path(state_path) if state_path else (paths.b_config_dir / "skills_state.json")
    tmp = Path(tmp_root) if tmp_root else (paths.cache_dir / "skill_import")

    repo = SkillRepository(proj, builtin)
    state = SkillStateStore(state_file)
    importer = SkillImporter(repo, tmp)
    provider = _default_summary_provider if with_summary else None
    service = SkillService(
        repo=repo,
        state=state,
        importer=importer,
        summary_provider=provider,
        on_change=[_invalidate_skill_loader],
    )
    return service


def set_service(service: Optional[SkillService]) -> None:
    """替换全局单例（测试用）。"""

    global _SERVICE
    with _LOCK:
        _SERVICE = service


def get_service() -> Optional[SkillService]:
    """获取全局技能服务单例（未初始化返回 None）。"""

    global _SERVICE
    with _LOCK:
        if _SERVICE is None:
            try:
                _SERVICE = create_default_service()
            except Exception:  # noqa: BLE001
                _SERVICE = None
        return _SERVICE


def reset_service() -> None:
    """清除全局单例（测试用）。"""

    set_service(None)
