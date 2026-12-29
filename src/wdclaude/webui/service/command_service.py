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
        extra = " ".join(parts[2:]).strip() if len(parts) > 2 else ""
        if extra:
            arg = f"{extra} {arg}".strip() if arg else extra
        display = (cmd + (" " + (argument or "").strip() if (argument or "").strip() else "")).strip()

        try:
            handler, arg, sub = self._dispatch(head, sub, arg)
            if handler is None:
                result = {
                    "ok": False,
                    "summary": f"未知命令：{display}",
                    "data": {},
                    "text": f"未知命令：{display}",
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

    def _dispatch(
        self, head: str, sub: str, arg: str = ""
    ) -> tuple[Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]], str, str]:
        """解析命令与子命令，返回 (handler, 剩余参数, 命中的子命令)。

        斜杠命令可能以两种形态传入：命令名含子命令（"/mem compaction"），
        或拆成 command="/mem" + argument="compaction"（前端按最长前缀匹配
        命令名后即采用此形态）。此处统一处理：无子命令时从参数首词识别
        已注册的子命令；若该命令没有默认处理函数，则参数首词必须是子命令。
        """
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
            "/init": {"": self._init, "file": self._init_file, "f": self._init_file},
            "/computer": {"": self._computer},
        }
        bucket = table.get(head)
        if bucket is None:
            return None, arg, sub
        if sub:
            return bucket.get(sub) or bucket.get(""), arg, sub
        if arg:
            first, _, rest = arg.partition(" ")
            if first in bucket:
                return bucket[first], rest.strip(), first
            if "" in bucket:
                return bucket[""], arg, ""
        return bucket.get(""), arg, sub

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
        # 记录「上下文重置边界」事件：历史重建只取该事件之后的事件，
        # 避免重启后把重置前的对话又恢复回模型上下文
        bus = getattr(runtime, "event_bus", None)
        if bus is not None:
            try:
                bus.push("session_reset", {"scope": "context"})
            except Exception:  # noqa: BLE001
                pass
        return {
            "ok": True,
            "summary": "已开启新的 Engine Session",
            "text": "已开启新 Session：模型上下文已重置（历史记录、记忆与日志文件保留）",
        }

    def _init_common(self, mode: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        """执行 /init（为当前配置的项目根生成工程树并注入当前会话上下文）。"""

        try:
            from ...cli.tree_visualizer import create_project_tree
            from ...paths import paths as _paths
            from ...utility.llm_api_msg import project_root_mgr

            root = project_root_mgr.project_root or _paths.code_project
            if root is None:
                return {"ok": False, "summary": "项目根未设置", "text": "项目根未设置"}
            ok_flag = create_project_tree(root_path=root, mode=mode)
            if not ok_flag:
                return {"ok": False, "summary": "项目工程树创建失败", "text": "项目工程树创建失败"}
            # 当前会话的 QueryLoop 存在时，把目录树注入其 api_messages（每个根仅一次）
            runtime = (ctx or {}).get("runtime")
            loop = getattr(runtime, "query_loop", None) if runtime is not None else None
            api_messages = getattr(loop, "api_messages", None) if loop is not None else None
            if api_messages is not None:
                try:
                    project_root_mgr.inject_tree_cache(api_messages)
                except Exception:  # noqa: BLE001
                    pass
            text = (
                f"项目工程树创建完成（project_root={root}）。"
                if mode == "init" else f"函数级摘要创建完成（project_root={root}）。"
            )
            return {"ok": True, "summary": text, "text": text, "data": {"project_root": str(root)}}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "summary": f"/init 执行失败：{exc}", "text": f"/init 执行失败：{exc}"}

    def _init(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        return self._init_common("init", ctx)

    def _init_file(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        return self._init_common("init_file", ctx)

    def _computer(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from ...cli.computer_use_cli import handle_computer_command

            outcome = handle_computer_command(arg or "")
            text = str(outcome.get("message", "") or "")
            return {
                "ok": bool(outcome.get("ok", True)),
                "summary": text.splitlines()[0][:80] if text else "Computer Use",
                "text": text,
                "data": outcome,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "summary": f"/computer 执行失败：{exc}", "text": f"/computer 执行失败：{exc}"}

    def _help(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        names: List[str] = []
        try:
            from ...command.builtin import BUILTIN_COMMAND_NAMES

            names.extend(list(BUILTIN_COMMAND_NAMES))
        except Exception:  # noqa: BLE001
            pass
        try:
            from ...command.scanner import CommandScanner
            from ...paths import paths as _paths

            scanned = CommandScanner(_paths.code_project).scan()
            for name in scanned.list_command_names():
                if name not in names:
                    names.append(name)
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": True,
            "summary": f"共 {len(names)} 个可用命令",
            "data": {"commands": list(names)},
            "text": "\n".join(names) or "（无可用命令）",
        }


def _format_kv(title: str, data: Any) -> str:
    """把结构化数据格式化为人类可读文本（等价 CLI 输出风格）。"""

    if not isinstance(data, dict):
        return f"{title}\n{data}"
    lines: List[str] = [title]
    for key, value in data.items():
        lines.append(f"  {key}: {value}")
    return "\n".join(lines)
