"""AgentRuntime：把 QueryLoop 的展示回调翻译为结构化事件。

关键约定（规格 2.1 / 5.1 / 13.1）：
- 引擎不显示，回调负责显示。Web 侧把 7 个回调实现为事件推送。
- 引擎是同步阻塞的，因此 ``send()`` 在独立 worker 线程中运行 ``QueryLoop.run()``。
- 全局串行闸门保证同一时刻只有一个会话在执行 Query。
- ``on_done`` 为本规格 D1 新增的可选回调；若当前引擎版本尚未支持，
  自动降级为「不传该参数」，功能仍可用（前端以 turn_end 为准）。

本模块不修改核心语义，仅做适配。
"""

from __future__ import annotations

import inspect
import os
import re
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

def _is_wdclaude_internal(path: Any) -> bool:
    """惰性调用 storage.is_internal_path（失败返回 False，不影响产物提取）。"""

    try:
        from ..storage import is_internal_path  # type: ignore

        return bool(is_internal_path(str(path or "")))
    except Exception:  # noqa: BLE001
        return False


def allowed_done_fallback() -> bool:
    """是否允许在引擎未支持 on_done 时兜底补发 done 事件。"""

    return True

from ..storage.conversation_store import ConversationStore
from .event_bus import EventBus
from .interrupt_service import ExecutionGate, InterruptService

__all__ = ["AgentRuntime"]


def _try_import_query_loop() -> Optional[type]:
    """惰性导入 QueryLoop，失败时返回 None。"""

    try:
        from ...query.query_loop import QueryLoop  # type: ignore

        return QueryLoop
    except Exception:  # noqa: BLE001
        return None


def _truncate(text: Any, limit: int = 20000) -> str:
    """把工具结果等长文本截断，附带标记。"""

    s = text if isinstance(text, str) else str(text)
    if len(s) <= limit:
        return s
    return s[:limit] + f"\n…[已截断，共 {len(s)} 字符]"


def _public_params(params: Any) -> dict:
    """剥离工具参数中的内部标记键（下划线开头，如 _is_unclosed/_error）。

    这些键是解析层的内部状态，展示到工具卡片里只会变成噪声。
    """
    if not isinstance(params, dict):
        return {}
    return {k: v for k, v in params.items() if not str(k).startswith("_")}


class AgentRuntime:
    """单个 Web 会话的执行运行时。"""

    _TOOL_RESULT_LIMIT = 20000

    def __init__(
        self,
        conversation_id: str,
        event_bus: EventBus,
        store: Optional[ConversationStore] = None,
        interrupt_service: Optional[InterruptService] = None,
        gate: Optional[ExecutionGate] = None,
        query_loop: Any = None,
    ) -> None:
        self.conversation_id = conversation_id
        self.event_bus = event_bus
        self.store = store
        self.interrupts = interrupt_service or InterruptService()
        self.gate = gate
        self._query_loop = query_loop
        self._status = "idle"
        self._lock = threading.RLock()
        self._worker: Optional[threading.Thread] = None
        self._call_seq = 0
        self._call_ids: Dict[str, str] = {}
        self._turn_index = 0
        self._done_emitted = False
        self._last_info_text = ""
        # 本次会话已记录过的产物路径（规范化 key），用于去重
        self._artifact_keys: set = set()
        # 是否已从事件日志重建过历史上下文（避免重复注入）
        self.history_restored = False

    # ---------- 属性 ----------

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def query_loop(self) -> Any:
        """返回（惰性创建的）QueryLoop 实例。"""

        if self._query_loop is None:
            self._query_loop = self._build_query_loop()
        return self._query_loop

    def _set_status(self, status: str) -> None:
        with self._lock:
            self._status = status
        self.event_bus.push("status", {"phase": status})

    # ---------- 会话产出目录（用户名 / 首次绘画时间 两级子目录） ----------

    def prepare_output_dir(self) -> str:
        """确定并注入本会话的产出目录（首次调用时生成并持久化时间戳）。

        两级子目录：一级 = 用户名（如 adm），二级 = 该会话第一次绘画/落盘的时间戳。
        已分配过的会话复用同一目录，保证同一会话产物落在同一处。
        """
        target = ""
        if self.store is not None:
            try:
                target = str(self.store.output_dir(self.conversation_id) or "")
            except Exception:  # noqa: BLE001
                target = ""
        try:
            from ...paths import paths as _paths
        except Exception:  # noqa: BLE001
            return target
        if not target:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            target = str(_paths.session_output_dir_for("", stamp))
            if self.store is not None:
                try:
                    self.store.set_output_dir(self.conversation_id, target)
                except Exception:  # noqa: BLE001
                    pass
        try:
            from ...paths import set_session_output

            set_session_output(target)
        except Exception:  # noqa: BLE001
            pass
        return target

    # ---------- 引擎创建 ----------

    def _build_query_loop(self) -> Any:
        """创建该会话独占的 QueryLoop 实例（每会话一个，禁止共享）。"""

        cls = _try_import_query_loop()
        if cls is None:
            return None
        loop = None
        try:
            loop = cls()
        except Exception:  # noqa: BLE001
            try:
                loop = cls(show_cli=False)
            except Exception:  # noqa: BLE001
                loop = None
        if loop is not None:
            try:
                # 视频分析中间文件按会话归类（spec/video_analysis_spec.md 第 3 节）
                loop.conversation_id = self.conversation_id
            except Exception:  # noqa: BLE001
                pass
        return loop

    # ---------- 事件推送回调（7 个） ----------

    def _cb_context_mgr(self, label: str = "") -> Callable[[], None]:
        """``on_context_mgr(label)`` 返回上下文管理器。

        引擎调用 ``with on_context_mgr("思考") :`` 时，
        在进入/退出时分别推送 thinking_start / thinking_end。
        """

        runtime = self

        class _Ctx:
            def __enter__(self) -> "_Ctx":
                runtime.event_bus.push("status", {"phase": "thinking_start", "label": label})
                return self

            def __exit__(self, exc_type, exc, tb) -> bool:
                runtime.event_bus.push("status", {"phase": "thinking_end", "label": label})
                return False

            def __call__(self) -> "_Ctx":
                return self

        return _Ctx()  # type: ignore[return-value]

    def _cb_print_info(self, msg: str = "") -> None:
        """系统提示 / 进度 / 系统提醒。"""

        text = str(msg or "")
        level = "info"
        upper = text.upper()
        if "[BLOCKED]" in upper or "[熔断]" in text:
            level = "warn"
        if "[ERROR]" in upper or "异常" in text or "失败" in text:
            level = "error"
        with self._lock:
            self._last_info_text = text
        self.event_bus.push("info", {"text": text, "level": level})

    def _cb_print_llm_rsp(self, text: str = "") -> None:
        """LLM 正文（Markdown）。"""

        self.event_bus.push(
            "llm_text",
            {"text": str(text or ""), "turn": self._turn_index, "format": "markdown"},
        )

    def _cb_print_llm_reasoning(self, text: str = "", turn: Any = None) -> None:
        """LLM 推理过程。"""

        self.event_bus.push(
            "llm_reasoning",
            {"text": str(text or ""), "turn": turn or self._turn_index},
        )

    def _cb_print_tool_call(self, name: str = "", params: Any = None) -> None:
        """工具调用开始。"""

        call_id = self._next_call_id(str(name or ""))
        self.event_bus.push(
            "tool_call",
            {"call_id": call_id, "tool": str(name or ""), "params": _public_params(params)},
        )

    def _cb_print_tool_result(self, name: str = "", result: Any = None, params: Any = None) -> None:
        """工具执行结果（与 tool_call 共享 call_id）。"""

        raw = result if isinstance(result, str) else repr(result)
        truncated = len(raw) > self._TOOL_RESULT_LIMIT
        call_id = self._last_call_id(str(name or ""))
        self.event_bus.push(
            "tool_result",
            {
                "call_id": call_id,
                "tool": str(name or ""),
                "result": _truncate(raw, self._TOOL_RESULT_LIMIT),
                "truncated": truncated,
                "params": _public_params(params),
            },
        )
        self._emit_artifact_if_any(str(name or ""), params or {}, raw)

    def _cb_on_todo_update(self, data: Any = None) -> None:
        """Todo 列表更新。"""

        items: List[Dict[str, Any]] = []
        if isinstance(data, dict):
            raw_items = data.get("items") or data.get("todos") or []
            for it in raw_items:
                if isinstance(it, dict):
                    items.append(it)
        elif isinstance(data, (list, tuple)):
            for it in data:
                if isinstance(it, dict):
                    items.append(it)
        self.event_bus.push("todo_update", {"items": items})

    def _cb_on_done(self, msg: str = "", synthetic: bool = False) -> None:
        """done 消息（规格 D1 新增可选回调）。"""

        with self._lock:
            self._done_emitted = True
        self.event_bus.push(
            "done",
            {"message": str(msg or ""), "synthetic": bool(synthetic)},
        )

    def _cb_on_progress(self, stage: str = "", pct: float = 0.0) -> None:
        """视频/音频管线进度（stage + pct）。"""

        self.event_bus.push(
            "progress",
            {"stage": str(stage or ""), "pct": round(float(pct or 0.0), 3)},
        )

    # ---------- call_id 管理 ----------

    def _next_call_id(self, tool: str) -> str:
        with self._lock:
            self._call_seq += 1
            call_id = f"call_{self._call_seq}"
            self._call_ids[tool] = call_id
            return call_id

    def _last_call_id(self, tool: str) -> str:
        with self._lock:
            call_id = self._call_ids.get(tool)
            if call_id is None:
                self._call_seq += 1
                call_id = f"call_{self._call_seq}"
                self._call_ids[tool] = call_id
            return call_id

    # ---------- 产物事件 ----------

    def _emit_artifact_if_any(self, tool: str, params: Any, result: str = "") -> None:
        """落盘类工具 -> 推送 artifact 事件并记录。

        - create / str_replace：参数中的 path 即产物路径（同一路径只保留一条，
          str_replace 原地修改只刷新已有条目的时间戳与来源工具）
        - image_generate / video_generate：从工具返回文本中解析落盘文件路径
        - bash：只认「已生成 / 已保存」等明确落盘语句里的新近文件
        - 属于 WDClaude 自身源码/运行数据的路径一律忽略
        """

        paths: List[str] = []
        if tool in {"create", "str_replace", "file_create", "file_str_replace"}:
            if isinstance(params, dict):
                path = str(params.get("path") or "")
                if path:
                    paths.append(path)
        elif tool in {"image_generate", "video_generate"}:
            paths = re.findall(
                r"^- (.+?\.(?:mp4|mov|webm|png|jpg|jpeg|webp|gif))",
                str(result or ""),
                flags=re.MULTILINE,
            )
        elif tool == "bash":
            paths = self._extract_artifact_paths_from_bash(str(result or ""))
        for path in paths:
            path = str(path or "").strip()
            if not path:
                continue
            if self._is_internal_path(path):
                continue
            key = self._artifact_key(path)
            updated = bool(key) and key in self._artifact_keys
            if key:
                self._artifact_keys.add(key)
            artifact = {
                "name": path.replace("\\", "/").rsplit("/", 1)[-1],
                "path": path,
                "kind": self._guess_kind(path),
                "source_tool": tool,
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "updated": updated,
            }
            self.event_bus.push("artifact", artifact)
            if self.store is not None:
                try:
                    self.store.append_artifact(self.conversation_id, artifact)
                except Exception:  # noqa: BLE001
                    pass

    @staticmethod
    def _extract_artifact_paths_from_bash(result: str) -> List[str]:
        """从 bash 工具输出中解析真实落盘的文件路径（去重、仅保留存在文件）。

        只认「已生成 / 已保存 / saved / written」这类明确落盘语句所在的行，
        且文件 mtime 必须是本次会话新近写入，避免把 dir / ls 的目录列表当成产物。
        """

        exts = (
            "pptx|ppt|docx|doc|xlsx|xls|pdf|md|txt|csv|json|html|png|jpg|jpeg|webp|gif|svg|mp4|mov|webm"
        )
        pattern = re.compile(
            r"((?:[A-Za-z]:[\\/]|/)[^\s\"'<>|]+?\.(?:" + exts + r"))", re.IGNORECASE | re.MULTILINE
        )
        marker = re.compile(
            r"(已生成|已保存|已创建|已写入|已导出|生成成功|保存成功|saved|written|generated|输出到|saved to|written to)",
            re.IGNORECASE,
        )
        now = time.time()
        found: List[str] = []
        for line in str(result or "").splitlines():
            if not marker.search(line):
                continue
            for match in pattern.findall(line):
                candidate = match.strip().rstrip(".,;)")
                if not candidate or candidate in found:
                    continue
                try:
                    if not os.path.isfile(candidate):
                        continue
                    if now - os.stat(candidate).st_mtime > 600:
                        continue
                except (OSError, ValueError):
                    continue
                found.append(candidate)
        return found

    @staticmethod
    def _artifact_key(path: Any) -> str:
        """产物路径的规范化去重键（大小写不敏感、统一正斜杠）。"""

        text = str(path or "").strip()
        if not text:
            return ""
        try:
            resolved = os.path.abspath(text)
        except (OSError, ValueError):
            resolved = text
        return resolved.replace("\\", "/").casefold()

    @staticmethod
    def _is_internal_path(path: str) -> bool:
        """路径是否落在 WDClaude 自身源码/基础设施目录下（这类文件不算产物）。"""

        return _is_wdclaude_internal(path)

    @staticmethod
    def _guess_kind(path: str) -> str:
        lowered = path.lower()
        if lowered.endswith(".md"):
            return "md"
        if lowered.endswith((".json", ".jsonl")):
            return "json"
        if lowered.endswith((".xlsx", ".xls")):
            return "excel"
        if lowered.endswith((".pptx", ".ppt", ".docx", ".doc", ".pdf")):
            return "document"
        if lowered.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".svg")):
            return "image"
        if lowered.endswith((".mp4", ".mov", ".webm", ".avi", ".mkv")):
            return "video"
        if lowered.endswith((".html", ".htm")):
            return "html"
        return "text"

    # ---------- 发送消息 ----------

    def send(self, user_message: str) -> Dict[str, Any]:
        """受理一条用户消息；立即返回受理结果，执行在 worker 线程中进行。"""

        if not str(user_message or "").strip():
            return {"ok": False, "code": "EMPTY_MESSAGE", "message": "消息内容不能为空"}

        with self._lock:
            if self._status == "running":
                return {
                    "ok": False,
                    "code": "BUSY",
                    "message": "当前会话有任务正在执行，请先中断或等待完成",
                }
            self._status = "running"
            self._done_emitted = False
            self._last_info_text = ""

        # 产出目录两级子目录：<workspace>/.wdclaude/tmp_output/<用户名>/<首次绘画时间>
        self.prepare_output_dir()

        self.event_bus.push("turn_start", {"turn": self._turn_index, "user_message": user_message})

        # 捕获调用线程（请求线程）登记的提问上下文，交给 worker 线程继承
        # （请求线程的 runtime.send() 立即返回并清理上下文，worker 稍后跑工具时
        #  需要靠这份副本来定位本会话的事件总线推送 ask_user 事件）
        from ..adapters import ask_user_bridge

        ctx = ask_user_bridge.take_context()

        self._worker = threading.Thread(
            target=self._run_worker,
            args=(user_message, ctx),
            name=f"webui-worker-{self.conversation_id}",
            daemon=True,
        )
        self._worker.start()
        return {"ok": True, "code": "ACCEPTED", "message": "已受理"}

    def _run_worker(self, user_message: str, ctx: Any = None) -> None:
        """worker 线程主体：加闸门、跑 QueryLoop、兜底收尾。"""

        started = time.time()
        from ..adapters import ask_user_bridge

        ask_user_bridge.bind_context(ctx)
        if self.gate is not None:
            self.gate.acquire(self.conversation_id)

        try:
            with self.interrupts.executing(self.conversation_id):
                self.prepare_output_dir()
                loop = self.query_loop
                if loop is None:
                    self.event_bus.push(
                        "error",
                        {"message": "QueryLoop 不可用，无法执行本次任务", "stage": "init"},
                    )
                else:
                    self._invoke_run(loop, user_message)
        except Exception as exc:  # noqa: BLE001
            self.event_bus.push(
                "error",
                {
                    "message": f"执行异常：{exc}",
                    "stage": "run",
                    "traceback": traceback.format_exc(limit=8),
                },
            )
        finally:
            ask_user_bridge.clear_current_thread_context()
            self._safe_finalize()
            self._turn_index += 1
            self.event_bus.push(
                "turn_end",
                {"turn": self._turn_index, "duration_ms": int((time.time() - started) * 1000)},
            )
            with self._lock:
                self._status = "idle"
            if self.gate is not None:
                self.gate.release()

    def _invoke_run(self, loop: Any, user_message: str) -> None:
        """调用 QueryLoop.run()，按引擎真实签名注入回调。

        引擎签名（query_loop.run）::

            run(user_input, on_context_mgr, print_info, print_llm_rsp,
                print_tool_call, print_tool_result,
                print_llm_reasoning=None, command_context=None,
                on_todo_update=None)

        首参为位置参数（用户输入），其余按关键字注入；不支持的参数自动跳过，
        以便引擎后续版本新增可选回调（如 on_done）时无需改动本适配层。
        """

        callbacks: Dict[str, Any] = {
            "on_context_mgr": self._cb_context_mgr,
            "print_info": self._cb_print_info,
            "print_llm_rsp": self._cb_print_llm_rsp,
            "print_llm_reasoning": self._cb_print_llm_reasoning,
            "print_tool_call": self._cb_print_tool_call,
            "print_tool_result": self._cb_print_tool_result,
            "on_todo_update": self._cb_on_todo_update,
            "on_done": self._cb_on_done,
            "on_progress": self._cb_on_progress,
        }

        try:
            sig = inspect.signature(loop.run)
            accepted = set(sig.parameters.keys())
        except (TypeError, ValueError):
            accepted = set(callbacks.keys())

        kwargs = {k: v for k, v in callbacks.items() if k in accepted}
        kwargs.setdefault("command_context", None)

        # 首个位置参数即用户输入（不同版本命名可能为 user_input / user_message）
        try:
            loop.run(user_message, **kwargs)
        finally:
            # 引擎未支持 on_done（当前版本）时，turn 结束时兜底补一个 done 事件，
            # 保证前端「任务完成」徽章一定出现（payload.synthetic 标注为兜底）。
            if not self._done_emitted and allowed_done_fallback():
                self._cb_on_done("任务完成", synthetic=True)

    def _safe_finalize(self) -> None:
        """兜底收尾：把会话日志路径与 token 快照推给前端。"""

        loop = self._query_loop
        if loop is None:
            return
        try:
            finalize = getattr(loop, "finalize_query", None)
            if callable(finalize):
                finalize()
        except Exception:  # noqa: BLE001
            pass
        self._emit_session_log_ready(loop)
        self._emit_token_usage(loop)

    def _emit_session_log_ready(self, loop: Any) -> None:
        session = getattr(loop, "session", None)
        path = ""
        for attr in ("file_path", "log_path", "md_path", "path"):
            value = getattr(session, attr, None)
            if isinstance(value, str) and value:
                path = value
                break
            if value is not None and hasattr(value, "__str__") and attr == "file_path":
                path = str(value)
                break
        if path:
            self.event_bus.push("session_log_ready", {"path": path})
            if self.store is not None:
                try:
                    self.store.add_engine_session(self.conversation_id, path)
                except Exception:  # noqa: BLE001
                    pass

    def _emit_token_usage(self, loop: Any) -> None:
        payload = {
            "prompt_cache_hit": int(getattr(loop, "prompt_cache_hit_tokens", 0) or 0),
            "prompt_cache_miss": int(getattr(loop, "prompt_cache_miss_tokens", 0) or 0),
            "completion": int(getattr(loop, "completion_tokens", 0) or 0),
        }
        payload["total"] = (
            payload["prompt_cache_hit"] + payload["prompt_cache_miss"] + payload["completion"]
        )
        self.event_bus.push("token_usage", payload)
        if self.store is not None:
            try:
                self.store.update_tokens(
                    self.conversation_id,
                    {
                        "prompt": payload["prompt_cache_hit"] + payload["prompt_cache_miss"],
                        "completion": payload["completion"],
                        "total": payload["total"],
                    },
                )
            except Exception:  # noqa: BLE001
                pass

    # ---------- 中断 ----------

    def interrupt(self) -> Dict[str, Any]:
        """请求中断当前会话的任务（不退出服务）。"""

        active = self.interrupts.request(self.conversation_id)
        self.event_bus.push("info", {"text": "已请求中断当前任务", "level": "warn"})
        return {"ok": True, "active": active, "message": "中断请求已提交"}

    def shutdown(self) -> None:
        """会话销毁：中断并等待 worker 结束（不杀进程）。"""

        self.interrupts.forget(self.conversation_id)
        worker = self._worker
        if worker is not None and worker.is_alive():
            self.interrupts.request(self.conversation_id)
            worker.join(timeout=5)
