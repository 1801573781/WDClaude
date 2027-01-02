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
        duration_ms = int((time.time() - t0) * 1000)
        result["duration_ms"] = duration_ms
        # 统一补充耗时行：所有命令的结果都带上「耗时」，不再只有整理命令才有
        text = str(result.get("text") or "").strip()
        if text and "耗时" not in text:
            result["text"] = f"{text}\n  耗时：{_format_duration_text(duration_ms)}"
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
                "ext": self._mem_extract,
                "compaction": self._mem_compaction,
                "com": self._mem_compaction,
                "evolution": self._mem_evolution,
                "evo": self._mem_evolution,
                "rt": self._mem_recall,
                "embedding": self._mem_embedding,
                "emb": self._mem_embedding,
                "remove": self._mem_remove,
                "rm": self._mem_remove,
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

            memory = create_memory(global_cfg)
            # 注入 LLM 调用函数：不注入时整理/进化的「LLM 辅助环节」
            #（语义合并、模式归纳）会因 _llm_chat_fn 为 None 被整体跳过，
            # 只剩规则合并，表现为「瞬间完成、实际什么都没做」。
            if memory is not None and hasattr(memory, "set_llm_chat_fn"):
                try:
                    from ...query import chat_llm  # type: ignore

                    memory.set_llm_chat_fn(chat_llm.simple_chat)
                except Exception:  # noqa: BLE001
                    pass
            return memory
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
        from ...memory_ex.progress import MemoryProgress, estimate_action_seconds

        total = self._pending_extract_count(memory)
        estimate = estimate_action_seconds(memory, "extract", total)
        MemoryProgress.start("extract", total, "个会话日志", estimate, stage="准备提取")
        if hasattr(memory, "set_counts_callback"):
            try:
                memory.set_counts_callback(
                    lambda done, all_count, stage, indeterminate=False, step=None, total_steps=None, unit=None: MemoryProgress.update(
                        processed=done,
                        total=all_count,
                        stage=stage,
                        indeterminate=bool(indeterminate),
                        step=step,
                        total_steps=total_steps,
                        unit=unit,
                    )
                )
            except Exception:  # noqa: BLE001
                pass
        ok_flag = True
        data: Dict[str, Any] = {}
        text = ""
        try:
            result = memory.extract() if hasattr(memory, "extract") else {}
            data = result if isinstance(result, dict) else {"result": result}
            text = _format_extract_text(data)
        except Exception as exc:  # noqa: BLE001
            ok_flag = False
            data = {"error": str(exc)}
            text = f"记忆提取失败：{exc}"
        finally:
            try:
                if hasattr(memory, "set_counts_callback"):
                    memory.set_counts_callback(None)
            except Exception:  # noqa: BLE001
                pass
            MemoryProgress.finish(ok_flag, text)
        return {
            "ok": ok_flag,
            "summary": "记忆提取完成" if ok_flag else "记忆提取失败",
            "data": data,
            "text": text,
        }

    @staticmethod
    def _pending_extract_count(memory: Any) -> int:
        """待提取的会话日志数量（用于进度总量与耗时估算）。"""
        try:
            stats = memory.stats() if hasattr(memory, "stats") else {}
            return int((stats or {}).get("md_pending", 0) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def _mem_compaction(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        memory = self._memory()
        if memory is None:
            return {"ok": False, "summary": "记忆模块不可用", "text": "记忆模块不可用"}
        from ...memory_ex.progress import MemoryProgress, estimate_action_seconds

        total_entries = 0
        pending_entries = 0
        try:
            stats_now = memory.stats() if hasattr(memory, "stats") else {}
            total_entries = int((stats_now or {}).get("layer1_entries", 0) or 0)
            pending_entries = int((stats_now or {}).get("unconsumed", 0) or 0)
        except Exception:  # noqa: BLE001
            total_entries = 0
            pending_entries = 0
        # 进度总量一律用「待合并的新增条数」：面板上方的待处理数字就是新增条数，
        # 全库条数只是比对参照，若显示「共 189 条记忆 / 条新增记忆」会让人误以为
        # 每次都要把整库重跑一遍。
        progress_total = pending_entries
        progress_unit = "条新增记忆"
        estimate = estimate_action_seconds(memory, "compaction", progress_total)
        MemoryProgress.start(
            "compaction", progress_total, progress_unit, estimate, stage="准备合并精简"
        )
        if hasattr(memory, "set_counts_callback"):
            try:
                memory.set_counts_callback(
                    lambda done, all_count, stage, indeterminate=False, step=None, total_steps=None, unit=None: MemoryProgress.update(
                        processed=done,
                        total=all_count,
                        stage=stage,
                        indeterminate=bool(indeterminate),
                        step=step,
                        total_steps=total_steps,
                        unit=unit,
                    )
                )
            except Exception:  # noqa: BLE001
                pass
        fn = getattr(memory, "compact_detailed", None) or getattr(memory, "compact", None)
        ok_flag = True
        data: Dict[str, Any] = {}
        try:
            result = fn() if callable(fn) else {}
            data = result if isinstance(result, dict) else {"result": result}
        except Exception as exc:  # noqa: BLE001
            ok_flag = False
            data = {"error": str(exc)}
        finally:
            try:
                if hasattr(memory, "set_counts_callback"):
                    memory.set_counts_callback(None)
            except Exception:  # noqa: BLE001
                pass
            if ok_flag:
                text = _format_compaction_text(data)
            else:
                text = f"记忆合并精简失败：{data.get('error', '')}"
            MemoryProgress.finish(ok_flag, text)
        merged = int(data.get("merged", 0) or 0)
        head = text.splitlines()[0] if text else "记忆合并精简完成"
        return {
            "ok": True,
            "summary": head,
            "data": data,
            "text": text,
        }

    def _mem_evolution(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        memory = self._memory()
        if memory is None:
            return {"ok": False, "summary": "记忆模块不可用", "text": "记忆模块不可用"}
        from ...memory_ex.progress import MemoryProgress, estimate_action_seconds

        total = 0
        try:
            stats_now = memory.stats() if hasattr(memory, "stats") else {}
            total = int((stats_now or {}).get("unevolved", 0) or 0)
        except Exception:  # noqa: BLE001
            total = 0
        estimate = estimate_action_seconds(memory, "evolution", total)
        MemoryProgress.start("evolution", total, "条记忆", estimate, stage="准备进化")
        if hasattr(memory, "set_counts_callback"):
            try:
                memory.set_counts_callback(
                    lambda done, all_count, stage, indeterminate=False, step=None, total_steps=None, unit=None: MemoryProgress.update(
                        processed=done,
                        total=all_count,
                        stage=stage,
                        indeterminate=bool(indeterminate),
                        step=step,
                        total_steps=total_steps,
                        unit=unit,
                    )
                )
            except Exception:  # noqa: BLE001
                pass
        fn = getattr(memory, "evolve", None)
        ok_flag = True
        data: Dict[str, Any] = {}
        text = ""
        try:
            result = fn() if callable(fn) else {}
            data = result if isinstance(result, dict) else {"result": result}
            text = _format_evolution_text(data)
        except Exception as exc:  # noqa: BLE001
            ok_flag = False
            data = {"error": str(exc)}
            text = f"记忆进化失败：{exc}"
        finally:
            try:
                if hasattr(memory, "set_counts_callback"):
                    memory.set_counts_callback(None)
            except Exception:  # noqa: BLE001
                pass
            MemoryProgress.finish(ok_flag, text.splitlines()[0] if text else "")
        return {
            "ok": ok_flag,
            "summary": text.splitlines()[0] if text else ("记忆进化完成" if ok_flag else "记忆进化失败"),
            "data": data,
            "text": text,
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
        text = _format_recall_text(query, result)
        return {
            "ok": True,
            "summary": f"召回测试：{query[:40]}",
            "data": data,
            "text": text,
        }

    def _mem_embedding(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from ...memory_ex.embedding import memory_embedding  # type: ignore

            run_embedding = getattr(memory_embedding, "run_embedding", None)
            if callable(run_embedding):
                result = run_embedding()
                if isinstance(result, str) and result.strip():
                    text = result.strip()
                elif isinstance(result, dict):
                    text = _format_kv("向量化完成", result)
                else:
                    text = "向量化完成"
                return {
                    "ok": True,
                    "summary": "向量化完成",
                    "data": result if isinstance(result, dict) else {"result": result},
                    "text": text,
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
        data = result if isinstance(result, dict) else {"result": result}
        lines = ["记忆已清除"]
        if isinstance(data, dict):
            total = data.get("total") or data.get("layer1_entries")
            if total is not None:
                lines.append(f"  清除条数：{total}")
            for key, label in (("layer1_entries", "正式记忆"), ("metadata_entries", "元数据条目")):
                value = data.get(key)
                if value:
                    lines.append(f"  {label}：{value}")
        return {
            "ok": True,
            "summary": "记忆已清除",
            "data": data,
            "text": "\n".join(lines),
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
        data = result if isinstance(result, dict) else {"result": result}
        text = _format_bug_extract_text(data)
        return {
            "ok": True,
            "summary": text.splitlines()[0] if text else "Bug 提取完成",
            "data": data,
            "text": text,
        }

    def _bug_recall(self, arg: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        base = self._bug_base()
        if base is None:
            return {"ok": False, "summary": "Bug 库不可用", "text": "Bug 库不可用"}
        fn = getattr(base, "retrieve", None)
        if not callable(fn):
            return {"ok": False, "summary": "Bug 库不支持召回", "text": "Bug 库不支持召回"}
        result = fn(arg)
        text = _format_recall_text(arg, result)
        return {
            "ok": True,
            "summary": f"Bug 召回：{arg[:40]}",
            "data": result if isinstance(result, dict) else {"result": repr(result)},
            "text": text,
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


def _format_extract_text(data: Dict[str, Any]) -> str:
    """记忆提取结果文案（与 CLI 输出口径一致）。"""
    if data.get("skipped"):
        return f"记忆提取跳过：{data.get('reason') or '无可提取内容'}"
    processed = int(data.get("processed", 0) or 0)
    extracted = int(data.get("extracted", 0) or 0)
    archived = int(data.get("marked_processed", 0) or 0)
    lines = [
        "记忆提取完成",
        f"  处理日志：{processed} 个",
        f"  提取记忆：{extracted} 条",
        f"  标记已处理：{archived} 个",
    ]
    for key, label in (
        ("filtered", "前置过滤"), ("llm_none", "LLM判定无价值"),
        ("timeout", "超时"), ("empty_response", "空响应"), ("error", "调用异常"),
    ):
        value = int(data.get(key, 0) or 0)
        if value:
            lines.append(f"  {label}：{value} 个")
    return "\n".join(lines)


def _format_compaction_text(data: Dict[str, Any]) -> str:
    """合并精简结果文案：说清楚合并了几组、淘汰几条、前后条数与耗时。"""
    skipped = bool(data.get("skipped"))
    before = data.get("layer1_before", 0)
    after = data.get("layer1_after", 0)
    duration_text = _format_duration_text(data.get("duration_ms", 0))
    if skipped:
        return (
            "记忆合并精简跳过：上次合并精简后记忆内容没有变化\n"
            f"  当前记忆条数：{before} 条\n"
            f"  耗时：{duration_text}"
        )
    merged_groups = int(data.get("merged_groups", data.get("merged", 0)) or 0)
    merged_entries = int(data.get("merged", 0) or 0)
    evicted = int(data.get("evicted", 0) or 0)
    reduction = int(data.get("reduction", max(0, int(before or 0) - int(after or 0))) or 0)
    lines = ["记忆合并精简完成"]
    if reduction > 0 or merged_groups > 0:
        detail = f"合并 {merged_groups} 组"
        if merged_entries and merged_groups:
            detail += f"：{merged_entries} 条内容重复的记忆合成 {merged_groups} 条"
        if reduction > 0:
            detail += f"，共减少 {reduction} 条"
        lines.append("  " + detail)
    if evicted > 0:
        lines.append(f"  淘汰 {evicted} 条低价值记忆")
    if (reduction <= 0 and merged_groups <= 0) and evicted <= 0:
        lines.append("  没有需要合并或淘汰的记忆")
    lines.append(f"  记忆条数：{before} 条 → {after} 条")
    rejected = int(data.get("rejected_groups", 0) or 0)
    if rejected:
        lines.append(
            f"  另有 {rejected} 组被判定为「把不相关记忆拼在一起」的合并建议，已自动跳过"
        )
    lines.append(f"  耗时：{duration_text}")
    return "\n".join(lines)


EVO_TYPE_LABELS: Dict[str, str] = {
    "PATTERN": "模式识别",
    "RESOLVED": "冲突消解",
    "GENERALIZED": "归纳通用规律",
    "TREND": "趋势预测",
}


def _format_evolution_text(data: Dict[str, Any]) -> str:
    """记忆进化结果文案（与 CLI 输出口径一致）。"""
    if data.get("skipped"):
        reason = data.get("reason") or ""
        if reason == "insufficient_accumulation":
            count = data.get("unevolved_count", 0)
            return f"记忆进化跳过：待进化记录不足（当前 {count} 条，未达到积累量阈值）"
        return f"记忆进化跳过：{reason or '无可进化内容'}"
    inner = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    generated = int(inner.get("evolutions_generated", 0) or 0)
    consumed = int(inner.get("layer0_consumed", 0) or 0)
    duration_text = _format_duration_text(data.get("duration_ms", 0))
    lines = [
        "记忆进化完成",
        f"  处理原始记忆：{consumed} 条",
        f"  生成新结论：{generated} 条"
        + ("" if generated else "（本次没有归纳出新的结论，原始记忆已标记为已进化）"),
        f"  模式识别：{int(inner.get('patterns_found', 0) or 0)} 条",
        f"  冲突消解：{int(inner.get('conflicts_resolved', 0) or 0)} 条",
        f"  归纳通用规律：{int(inner.get('generalizations_found', 0) or 0)} 条",
        f"  趋势预测：{int(inner.get('trends_found', 0) or 0)} 条",
    ]
    # 各批次 LLM 调用是否正常：失败/超时的批次等于这部分记忆「没进化出结果」
    diags = data.get("diagnostics") if isinstance(data.get("diagnostics"), list) else []
    if diags:
        failed = [d for d in diags if isinstance(d, dict) and d.get("llm_status") not in ("success", None)]
        if failed:
            lines.append(
                f"  未产出结论的批次：{len(failed)}/{len(diags)} 批（模型调用失败或超时，"
                f"这些原始记忆已标记为已进化，不会自动重试）"
            )
    consumed_ids = [
        str(e.get("id") or "") for e in (data.get("consumed_entries") or []) if isinstance(e, dict)
    ]
    if consumed_ids:
        lines.append(f"  参与进化的原始条目：{len([i for i in consumed_ids if i])} 条（已标记为已进化）")
    lines.append(f"  耗时：{duration_text}")
    evolutions = [e for e in (data.get("evolutions") or []) if isinstance(e, dict)]
    for i, evo in enumerate(evolutions, 1):
        conclusion = str(evo.get("conclusion") or "").strip()
        if not conclusion:
            continue
        evo_type = EVO_TYPE_LABELS.get(str(evo.get("type") or ""), str(evo.get("type") or ""))
        sources = evo.get("sources") if isinstance(evo.get("sources"), list) else []
        lines.append(f"  {i}. [{evo_type}] {conclusion}")
        if sources:
            lines.append(f"     来源：{', '.join(str(s) for s in sources[:8])}")
        else:
            lines.append("     来源：本次模型未给出具体来源条目")
    return "\n".join(lines)


def _format_bug_extract_text(data: Dict[str, Any]) -> str:
    """Bug 提取结果文案。"""
    if data.get("skipped"):
        return f"Bug 提取跳过：{data.get('reason') or '无可提取内容'}"
    lines = [
        "Bug 提取完成",
        f"  处理日志：{int(data.get('processed', 0) or 0)} 个",
        f"  新增Bug：{int(data.get('extracted', 0) or 0)} 条",
    ]
    for key, label in (
        ("skipped", "跳过"), ("llm_none", "LLM判定无Bug"), ("timeout", "超时"),
        ("empty_response", "空响应"), ("error", "调用异常"),
    ):
        value = int(data.get(key, 0) or 0)
        if value:
            lines.append(f"  {label}：{value} 个")
    return "\n".join(lines)


# 结构化结果键名 → 中文标签（各命令 kv 输出共用，不再暴露内部字段名）
_KV_LABELS: Dict[str, str] = {
    "backend": "存储方式",
    "layer1_entries": "记忆总条数",
    "layer1_lines": "索引文件行数",
    "layer1_tokens": "索引估算词元",
    "metadata_entries": "元数据条目数",
    "unconsumed": "待消费",
    "unevolved": "待进化条数",
    "compaction_logs": "合并精简记录条数",
    "evolution_logs": "进化记录条数",
    "md_total": "会话日志总数",
    "md_extracted": "已提取会话",
    "md_pending": "待提取会话",
    "prompt_cache_hit": "输入(缓存命中)",
    "prompt_cache_miss": "输入(未命中)",
    "completion_tokens": "输出词元",
    "total": "合计",
    "stats_dir": "统计目录",
    "files": "文件数",
    "code": "代码行",
    "blank": "空行",
    "comment": "注释行",
}


def _format_recall_text(query: str, result: Any) -> str:
    """召回测试结果文案：给出策略、命中条数与条目摘要。"""
    if isinstance(result, list):
        lines = [f"召回测试完成（查询：{query}），命中 {len(result)} 条"]
        for i, item in enumerate(result[:5], 1):
            if isinstance(item, dict):
                title = item.get("title") or item.get("content") or item.get("summary") or ""
                module = item.get("module") or ""
                lines.append(f"  [{i}] {module + ' ' if module else ''}{str(title)[:80]}")
            else:
                lines.append(f"  [{i}] {str(item)[:80]}")
        return "\n".join(lines)
    if hasattr(result, "strategy_desc"):
        stages = getattr(result, "stages", []) or []
        stage_desc = "，".join(
            f"{getattr(s, 'stage_name', '')} {getattr(s, 'count', 0)} 条" for s in stages
        )
        lines = [
            f"召回测试完成（查询：{query}）",
            f"  策略：{getattr(result, 'strategy_desc', '')}",
            f"  命中：{getattr(result, 'final_count', 0)} 条",
        ]
        if stage_desc:
            lines.append(f"  各阶段：{stage_desc}")
        for i, item in enumerate((getattr(result, "final_items", []) or [])[:5], 1):
            if isinstance(item, dict):
                lines.append(f"  [{i}] {str(item.get('content') or '')[:80]}")
        return "\n".join(lines)
    return f"召回测试完成（查询：{query}）"


def _format_duration_text(duration_ms: Any) -> str:
    """耗时文案：≥1 秒显示「毫秒 ms（X.XXX 秒）」，不足 1 秒只显示毫秒。"""
    try:
        ms = int(duration_ms or 0)
    except (TypeError, ValueError):
        ms = 0
    if ms >= 1000:
        seconds = f"{ms / 1000:.3f}".rstrip("0").rstrip(".")
        return f"{ms} ms（{seconds} 秒）"
    return f"{ms} ms"


def _format_kv(title: str, data: Any) -> str:
    """把结构化数据格式化为人类可读文本（等价 CLI 输出风格）。"""

    if not isinstance(data, dict):
        return f"{title}\n{data}"
    lines: List[str] = [title]
    for key, value in data.items():
        label = _KV_LABELS.get(str(key), str(key))
        lines.append(f"  {label}：{value}")
    return "\n".join(lines)
