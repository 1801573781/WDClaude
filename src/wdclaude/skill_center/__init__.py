"""技能中心领域模块（无 Web 框架依赖）。

对外只暴露 SkillService / create_default_service / get_service / SkillError。
"""

from __future__ import annotations

from .errors import SkillError
from .factory import create_default_service, get_service, reset_service, set_service
from .service import SkillService

__all__ = [
    "SkillError",
    "SkillService",
    "create_default_service",
    "get_service",
    "reset_service",
    "set_service",
]
