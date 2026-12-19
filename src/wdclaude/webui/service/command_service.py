"""CommandService：斜杠命令的结构化执行（规格 5.3）。

原则：**只调用既有实现，不重写业务逻辑**。
返回统一结构::

    {"ok": bool, "command": "/mem show", "summary": "...", "data": {...},
     "text": "...", "artifacts": [...], "started_at": ..., "ended_at": ...,
     "duration_ms": ...}

核心模块采用「存在即调用」的防御式接入：若某能力在当前版本不可用，
返回 ``ok=False`` + 明确说明，而不是崩溃。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

__all__ = ["CommandService"]


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class CommandService:
    """斜杠命令结构化服务。"""

    def __init__(self, project_service: Any = None, artifact_service: Any = None) -> None:
        self.projects = project_service
        self.artifacts = artifact_service

    # ---------- 统一执行入口 ----------

    def execute(self, command: str, argument: str = "", context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """按命令名分发；未识别命令返回 ok=False。"""

        started = _now_iso()
        t0 = time.time()
        cmd = (command or "").strip()
        if not cmd.startswith("/"):
            cmd = "/" + cmd if cmd else ""
        parts = cmd.split()
        head = parts[0] if parts else ""
        sub = parts[1] if len(parts) > 1 else ""
        arg = (argument or "").strip()

        try:
            handler = self._dispatch(head, sub)
            if handler is None:
                result = {
                    "ok": False,
                    "summary": f"未知命令：{cmd}",
                    "data": {},
                    "text": f"未知命令：{cmd}",
                    "artifacts": [],
                }
            else:
                result = handler(arg, context or {})
        except Exception as exc:  # noqa: BLE001
            result = {
                "ok": False,
                "summary": f"命令执行异常：{exc}",
                "data": {"error": str(exc)},
                "text": f"命令执行失败：{exc}",
                "artifacts": [],
            }

        result.setdefault("ok", True)
        result.setdefault("data", {})
        result.setdefault("text", "")
        result.setdefault("artifacts", [])
        result["command"] = cmd
        result["started_at"] = started
        result["ended_at"] = _now_iso()
        result["duration_ms"] = int((time.time() - t0) * 1000)
        return result

    def _dispatch(self, head: str, sub: str) -> Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]]:
        table: Dict[str, Dict[str, Callable[[str, Dict[str, Any]], Dict[str, Any]]]] = {
            "/mem": {
                "show": self._mem_show,
                "extract": self._mem_extract,
                "compaction": self._mem_compaction,
                "evolution": self._mem_evolution,
                "rt": self._mem_recall,
                "embedding": self._mem_embedding,
                "remove": self._mem_remove,
            },
            "/bug": {
                "show": self._bug_show,
                "ext": self._bug_extract,
                "rt": self._bug_recall,
                "rm": self._bug_remove,
            },
            "/cs": {"": self._code_statistics},
            "/tokens": {"": self._tokens},
            "/new": {"session": self._new_session, "": self._new_session},
            "/help": {"": self._help},
        }
        bucket = table.get(head)
        if bucket is None:
            return None
        return bucket.get(sub) or bucket.get("")

    # ---------- 记忆 ----------

    def _memory(self) -> Any:
        try:
            from ...memory_ex.factory import create_memory  # type: ignore
            from ...utility.config_loader import global_cfg  # type: ignore

            return create_memory(global_cfg)
        except Exception:  # noqa: BLE001
            return None

    def _mem_show(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        memory = self._memory()
        if memory is None:
            return {"ok": False, "summary": "记忆模块不可用", "text": "记忆模块不可用"}
        stats = memory.stats() if hasattr(memory, "stats") else {}
        return {
            "ok": True,
            "summary": "记忆概览",
            "data": stats if isinstance(stats, dict) else {"raw": stats},
            "text": _format_kv("记忆概览", stats),
        }

    def _mem_extract(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        memory = self._memory()
        if memory is None:
            return {"ok": False, "summary": "记忆模块不可用", "text": "记忆模块不可用"}
        result = memory.extract() if hasattr(memory, "extract") else {}
        return {
            "ok": True,
            "summary": "记忆提取完成",
            "data": result if isinstance(result, dict) else {"result": result},
            "text": "记忆提取完成",
        }

    def _mem_compaction(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        memory = self._memory()
        if memory is None:
            return {"ok": False, "summary": "记忆模块不可用", "text": "记忆模块不可用"}
        fn = getattr(memory, "compact_detailed", None) or getattr(memory, "compact", None)
        result = fn() if callable(fn) else {}
        return {
            "ok": True,
            "summary": "记忆整理完成",
            "data": result if isinstance(result, dict) else {"result": result},
            "text": "记忆整理完成",
        }

    def _mem_evolution(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        memory = self._memory()
        if memory is None:
            return {"ok": False, "summary": "记忆模块不可用", "text": "记忆模块不可用"}
        fn = getattr(memory, "evolve", None)
        result = fn() if callable(fn) else {}
        return {
            "ok": True,
            "summary": "记忆进化完成",
            "data": result if isinstance(result, dict) else {"result": result},
            "text": "记忆进化完成",
        }

    def _mem_recall(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        memory = self._memory()
        if memory is None:
            return {"ok": False, "summary": "记忆模块不可用", "text": "记忆模块不可用"}
        query = arg or str(ctx.get("query") or "")
        fn = getattr(memory, "retrieve_detailed", None) or getattr(memory, "retrieve", None)
        if not callable(fn):
            return {"ok": False, "summary": "当前记忆后端不支持召回测试", "text": "不支持召回测试"}
        result = fn(query)
        data = result if isinstance(result, dict) else {"result": repr(result)}
        return {
            "ok": True,
            "summary": f"召回测试：{query[:40]}",
            "data": data,
            "text": f"召回测试完成（query={query}）",
        }

    def _mem_embedding(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from ...memory_ex.embedding import memory_embedding  # type: ignore

            run_embedding = getattr(memory_embedding, "run_embedding", None)
            if callable(run_embedding):
                result = run_embedding()
                return {
                    "ok": True,
                    "summary": "向量化完成",
                    "data": result if isinstance(result, dict) else {"result": result},
                    "text": "向量化完成",
                }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "summary": f"向量化不可用：{exc}", "text": f"向量化不可用：{exc}"}
        return {"ok": False, "summary": "向量化入口不可用", "text": "向量化入口不可用"}

    def _mem_remove(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        memory = self._memory()
        if memory is None:
            return {"ok": False, "summary": "记忆模块不可用", "text": "记忆模块不可用"}
        fn = getattr(memory, "clear_all", None)
        if not callable(fn):
            return {"ok": False, "summary": "当前后端不支持清除", "text": "不支持清除记忆"}
        result = fn()
        return {
            "ok": True,
            "summary": "记忆已清除",
            "data": result if isinstance(result, dict) else {"result": result},
            "text": "记忆已清除",
        }

    # ---------- Bug 库 ----------

    def _bug_base(self) -> Any:
        try:
            from ...memory_ex.bug_base.bug_base import BugBase  # type: ignore

            return BugBase()
        except Exception:  # noqa: BLE001
            return None

    def _bug_show(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        base = self._bug_base()
        if base is None:
            return {"ok": False, "summary": "Bug 库不可用", "text": "Bug 库不可用"}
        fn = getattr(base, "get_stats", None)
        stats = fn() if callable(fn) else {}
        return {
            "ok": True,
            "summary": "Bug 库概览",
            "data": stats if isinstance(stats, dict) else {"result": stats},
            "text": _format_kv("Bug 库概览", stats),
        }

    def _bug_extract(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        base = self._bug_base()
        if base is None:
            return {"ok": False, "summary": "Bug 库不可用", "text": "Bug 库不可用"}
        fn = getattr(base, "extract_from_md_logs", None)
        result = fn() if callable(fn) else {}
        return {
            "ok": True,
            "summary": "Bug 提取完成",
            "data": result if isinstance(result, dict) else {"result": result},
            "text": "Bug 提取完成",
        }

    def _bug_recall(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        base = self._bug_base()
        if base is None:
            return {"ok": False, "summary": "Bug 库不可用", "text": "Bug 库不可用"}
        fn = getattr(base, "retrieve", None)
        if not callable(fn):
            return {"ok": False, "summary": "Bug 库不支持召回", "text": "Bug 库不支持召回"}
        result = fn(arg)
        return {
            "ok": True,
            "summary": f"Bug 召回：{arg[:40]}",
            "data": result if isinstance(result, dict) else {"result": repr(result)},
            "text": f"Bug 召回完成（query={arg}）",
        }

    def _bug_remove(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        base = self._bug_base()
        if base is None:
            return {"ok": False, "summary": "Bug 库不可用", "text": "Bug 库不可用"}
        for name in ("clear_all", "remove_all", "clear"):
            fn = getattr(base, name, None)
            if callable(fn):
                result = fn()
                return {
                    "ok": True,
                    "summary": "Bug 库已清除",
                    "data": result if isinstance(result, dict) else {"result": result},
                    "text": "Bug 库已清除",
                }
        return {"ok": False, "summary": "不支持清除 Bug 库", "text": "不支持清除 Bug 库"}

    # ---------- 其他 ----------

    def _code_statistics(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from ...cli.code_statistics import code_statistics  # type: ignore

            target = arg or (str(self.projects.project_root) if self.projects else "")
            result = code_statistics(target) if target else code_statistics()
            return {
                "ok": True,
                "summary": "代码统计完成",
                "data": result if isinstance(result, dict) else {"result": result},
                "text": _format_kv("代码统计", result),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "summary": f"代码统计不可用：{exc}", "text": f"代码统计不可用：{exc}"}

    def _tokens(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from ...utility.token_statistics import get_token_summary  # type: ignore

            summary = get_token_summary()
            return {
                "ok": True,
                "summary": "Token 统计",
                "data": summary if isinstance(summary, dict) else {"result": summary},
                "text": _format_kv("Token 统计", summary),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "summary": f"Token 统计不可用：{exc}", "text": f"Token 统计不可用：{exc}"}

    def _new_session(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        runtime = ctx.get("runtime")
        if runtime is None:
            return {"ok": False, "summary": "会话不可用", "text": "会话不可用"}
        loop = getattr(runtime, "query_loop", None)
        if loop is None or not hasattr(loop, "new_session"):
            return {"ok": False, "summary": "引擎不支持新建 Session", "text": "不支持新建 Session"}
        loop.new_session()
        return {"ok": True, "summary": "已开启新的 Engine Session", "text": "新 Session 已开启"}

    def _help(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from ...command.registry import registry  # type: ignore

            names = registry.list_command_names() if hasattr(registry, "list_command_names") else []
        except Exception:  # noqa: BLE001
            names = []
        return {
            "ok": True,
            "summary": f"共 {len(names)} 个已注册命令",
            "data": {"commands": list(names)},
            "text": "\n".join(list(names)) or "（无已注册命令）",
        }


def _format_kv(title: str, data: Any) -> str:
    """把结构化数据格式化为人类可读文本（等价 CLI 输出风格）。"""

    if not isinstance(data, dict):
        return f"{title}\n{data}"
    lines: List[str] = [title]
    for key, value in data.items():
        lines.append(f"  {key}: {value}")
    return "\n".join(lines)
