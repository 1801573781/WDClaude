"""REST 路由包与共享依赖容器（应用态单例）。

各路由模块通过 ``deps`` 取得同一套服务实例：
SessionManager / CommandService / ArtifactService / ProjectService / AuthManager。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

__all__ = ["deps", "init_deps", "get"]


class _Deps:
    """应用态依赖容器。"""

    def __init__(self) -> None:
        self.sessions: Any = None
        self.commands: Any = None
        self.projects: Any = None
        self.artifacts: Any = None
        self.auth: Any = None
        self.skills: Any = None
        self.started_at: str = ""
        self.version: str = "0.1.0"

    def init(
        self,
        sessions: Any,
        commands: Any,
        projects: Any,
        artifacts: Any,
        auth: Any = None,
        skills: Any = None,
    ) -> None:
        self.sessions = sessions
        self.commands = commands
        self.projects = projects
        self.artifacts = artifacts
        self.auth = auth
        self.skills = skills

    def snapshot(self) -> Dict[str, Any]:
        return {
            "sessions": self.sessions is not None,
            "commands": self.commands is not None,
            "projects": self.projects is not None,
            "artifacts": self.artifacts is not None,
            "auth": self.auth is not None,
        }


deps = _Deps()


def init_deps(
    sessions: Any,
    commands: Any,
    projects: Any,
    artifacts: Any,
    auth: Any = None,
    skills: Any = None,
) -> _Deps:
    """初始化全局依赖容器。"""

    deps.init(sessions, commands, projects, artifacts, auth, skills)
    return deps


def get(name: str) -> Optional[Any]:
    """按名字取依赖（便于测试替换）。"""

    return getattr(deps, name, None)
