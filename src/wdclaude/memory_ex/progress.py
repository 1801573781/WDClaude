"""记忆长耗时操作（提取 / 合并精简 / 进化）的实时进度跟踪与耗时估算。

三项操作都在线程池里同步执行，Web 端通过轮询 ``GET /api/memory/progress``
拿到「已处理多少 / 共多少 / 当前阶段 / 已用与预计剩余时间」，
避免用户看到按钮只有「处理中…」却不知道进行到哪里、还要等多久。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

_LOCK = threading.Lock()

# 最近几次同类操作的实测耗时：(本次待处理条数, 实际耗时秒数)
_LAST_MEASURED: Dict[str, List[Any]] = {}

_STATE: Dict[str, Any] = {
    "action": "",
    "running": False,
    "done": False,
    "ok": True,
    "summary": "",
    "stage": "",
    "step": 0,
    "total_steps": 0,
    "processed": 0,
    "total": 0,
    "unit": "",
    "started_at": 0.0,
    "updated_at": 0.0,
    "finished_at": 0.0,
    "duration_ms": 0,
    "estimate_seconds": 0.0,
    "indeterminate": False,
}


class MemoryProgress:
    """单槽位进度记录（同一时刻只跟踪一项记忆操作）。"""

    @staticmethod
    def start(
        action: str,
        total: int,
        unit: str,
        estimate_seconds: float = 0.0,
        stage: str = "准备中",
        step: int = 1,
        total_steps: int = 1,
    ) -> None:
        """记录一项操作开始。

        step / total_steps 表示本次操作分几个阶段（例如合并精简分
        「规则合并 → 模型语义合并 → 淘汰」三步），进度条按阶段推进，
        避免某一阶段不可细分时把进度条一次性推到 100%。
        """

        now = time.time()
        with _LOCK:
            _STATE.update(
                {
                    "action": action,
                    "running": True,
                    "done": False,
                    "ok": True,
                    "summary": "",
                    "stage": stage,
                    "step": max(1, int(step or 1)),
                    "total_steps": max(1, int(total_steps or 1)),
                    "processed": 0,
                    "total": max(0, int(total or 0)),
                    "unit": unit,
                    "started_at": now,
                    "updated_at": now,
                    "finished_at": 0.0,
                    "duration_ms": 0,
                    "estimate_seconds": float(estimate_seconds or 0.0),
                    "indeterminate": False,
                    # 剩余时间单调不增：记录上次值与其时刻，供 snapshot 比较
                    "eta_value": None,
                    "eta_at": 0.0,
                    "eta_step": 0,
                }
            )

    @staticmethod
    def update(
        processed: Optional[int] = None,
        total: Optional[int] = None,
        stage: Optional[str] = None,
        step: Optional[int] = None,
        total_steps: Optional[int] = None,
        unit: Optional[str] = None,
        indeterminate: bool = False,
    ) -> None:
        """更新进度（未在运行中则忽略）。

        indeterminate=True 表示当前阶段无法细分为条数（例如把所有条目一次性
        交给模型做语义合并），此时保留上一次的可计数进度，进度条不再前进，
        预计时间改用本次预估总耗时减去已用时间，避免出现「362/362 却还要跑」。
        """

        now = time.time()
        with _LOCK:
            if not _STATE.get("running"):
                return
            if indeterminate:
                _STATE["indeterminate"] = True
            else:
                _STATE["indeterminate"] = False
            if processed is not None:
                _STATE["processed"] = max(0, int(processed))
            if total is not None:
                _STATE["total"] = max(0, int(total))
            if stage:
                _STATE["stage"] = str(stage)
            if step is not None:
                _STATE["step"] = max(1, int(step))
            if total_steps is not None:
                _STATE["total_steps"] = max(1, int(total_steps))
            if unit:
                _STATE["unit"] = str(unit)
            _STATE["updated_at"] = now

    @staticmethod
    def finish(ok: bool, summary: str = "") -> None:
        """记录操作结束。"""

        now = time.time()
        with _LOCK:
            started = float(_STATE.get("started_at") or now)
            _STATE["running"] = False
            _STATE["done"] = True
            _STATE["ok"] = bool(ok)
            _STATE["summary"] = str(summary or "")
            _STATE["finished_at"] = now
            _STATE["updated_at"] = now
            _STATE["duration_ms"] = int(max(0.0, now - started) * 1000)
            _STATE["processed"] = int(_STATE.get("total") or 0)


    @staticmethod
    def snapshot() -> Dict[str, Any]:
        """返回当前进度快照（供轮询接口使用）。"""

        now = time.time()
        with _LOCK:
            state = dict(_STATE)
        started = float(state.get("started_at") or 0.0)
        running = bool(state.get("running"))
        elapsed = (now - started) if (running and started) else float(state.get("duration_ms") or 0) / 1000.0
        total = int(state.get("total") or 0)
        processed = int(state.get("processed") or 0)
        step = int(state.get("step") or 0)
        total_steps = int(state.get("total_steps") or 0)
        frac = min(1.0, max(0.0, (processed / total) if total > 0 else 0.0))
        if total_steps > 0 and step > 0:
            percent = ((step - 1) + frac) / total_steps
        else:
            percent = frac
        percent = min(1.0, max(0.0, percent))
        estimate = float(state.get("estimate_seconds") or 0.0)
        indeterminate = bool(state.get("indeterminate"))
        if indeterminate and total_steps > 0 and step > 0:
            # 无法细分的阶段（模型语义合并）：进度停在当前阶段起点，不做虚假推进
            percent = (step - 1) / total_steps
        eta_seconds: Optional[float] = None
        if running and started:
            if indeterminate:
                # 该阶段无法按条细分（把全部条目一次性交给模型做语义合并），
                # 剩余时间无法可信估算：返回 None，前端改为只显示「已用时」。
                eta_seconds = None
            else:
                # 剩余时间只降不升（同一操作内单调不增）：
                # 1) 静态预估（本次预计约 N 秒）固定不变，只用「N - 已用时间」倒计时；
                # 2) 已跑了一段且确有进度时，再用「已用时间 / 已完成比例」外推；
                # 3) 两者取小，并与上一轮剩余时间比较只取更小值。
                # 此前直接用 elapsed / percent 外推，当进度停在一批模型调用中间、
                # percent 不动而 elapsed 增长时，剩余时间会越算越多
                #（8 秒 → 9 秒 → 10 秒 → 13 秒 → 30 秒），看起来极不合理。
                candidates: List[float] = []
                if estimate > 0:
                    candidates.append(max(0.0, estimate - elapsed))
                if percent >= 0.05 and elapsed >= 2.0:
                    candidates.append(max(0.0, elapsed / percent - elapsed))
                computed = min(candidates) if candidates else None
                prev_eta = state.get("eta_value")
                prev_at = float(state.get("eta_at") or 0.0)
                if computed is None and prev_eta is None:
                    eta_seconds = None
                else:
                    if computed is None:
                        computed = float(prev_eta)
                    if prev_eta is not None:
                        countdown = max(0.0, float(prev_eta) - max(0.0, now - prev_at))
                        computed = min(computed, countdown)
                    # 只要操作还在运行，就不显示「预计还需 0 秒」。
                    eta_seconds = max(1.0, computed)
        if running and eta_seconds is not None:
            with _LOCK:
                _STATE["eta_value"] = float(eta_seconds)
                _STATE["eta_at"] = now
                _STATE["eta_step"] = step
        state.update(
            {
                "elapsed_ms": int(max(0.0, elapsed) * 1000),
                "percent": round(percent, 4),
                "eta_seconds": round(eta_seconds, 1) if eta_seconds is not None else None,
                "estimate_seconds": round(estimate, 1),
                "indeterminate": indeterminate,
            }
        )
        return state


def _record_measured(action: str, count: int, seconds: float) -> None:
    """记录一次真实耗时，供下次估算参考（保留最近 3 次）。"""

    if not action:
        return
    with _LOCK:
        hist = _LAST_MEASURED.setdefault(action, [])
        hist.append((max(0, int(count or 0)), float(seconds)))
        del hist[:-3]


def _measured_hint(action: str, count: int) -> Optional[float]:
    """依据最近一次同类操作的实测耗时估算本次（按条数等比放大）。"""

    with _LOCK:
        hist = list(_LAST_MEASURED.get(action) or [])
    for last_count, last_seconds in reversed(hist):
        if last_seconds <= 0:
            continue
        if last_count <= 0:
            continue
        return max(3.0, last_seconds / last_count * max(1, count))
    return None


def estimate_action_seconds(memory: Any, action: str, count: int = 0) -> float:
    """估算一次记忆操作的耗时（秒）。

    优先参考「最近一次同类操作的实测耗时」——模型与算法不变时，
    最近一次的实测最能代表本次；跨进程尚未实测过时，再退回
    合并精简 / 进化历史里的记录，最后才是按条数的经验值。
    """

    count = max(0, int(count or 0))
    if action == "extract":
        if count <= 0:
            return 0.0
        hint = _measured_hint("extract", count)
        if hint is not None:
            return hint
        # 兜底：单条会话日志提取约 4 秒（实测 3~5 秒），避免首次就报「预计 20 秒」
        return max(5.0, 5.0 * count)
    if action == "compaction":
        if count <= 0:
            return 0.0
        hint = _measured_hint("compaction", count)
        if hint is not None:
            return hint
        durations: List[float] = []
        try:
            logs = memory.list_compactions(5) if hasattr(memory, "list_compactions") else {}
            for item in (logs or {}).get("items", []) or []:
                if item.get("skipped"):
                    continue
                ms = float(item.get("duration_ms") or 0)
                if ms >= 1000:
                    durations.append(ms / 1000.0)
        except Exception:  # noqa: BLE001
            durations = []
        if durations:
            # 取最近 3 次的中位数：单次偶发慢/快不会把预估带偏
            recent = sorted(durations[:3])
            mid = recent[len(recent) // 2]
            return max(3.0, float(mid))
        return 6.0 if count <= 5 else 45.0
    if action == "evolution":
        if count <= 0:
            return 0.0
        batches = max(1, (count + 49) // 50)
        per_batch: List[float] = []
        try:
            logs = memory.list_evolutions(5) if hasattr(memory, "list_evolutions") else {}
            for item in (logs or {}).get("items", []) or []:
                inner = item.get("stats") if isinstance(item.get("stats"), dict) else {}
                consumed = int(inner.get("layer0_consumed", 0) or 0)
                ms = float(item.get("duration_ms") or 0)
                # 优先用历史记录里真实的批次数（按标签聚类后的批次数可能与
                # 单纯按 50 条一批算出来的不同），没有时再按 50 条一批估算
                real_batches = len(item.get("diagnostics") or []) if isinstance(item.get("diagnostics"), list) else 0
                est_batches = max(1, real_batches or ((consumed + 49) // 50))
                if ms >= 1000:
                    per_batch.append(ms / 1000.0 / est_batches)
        except Exception:  # noqa: BLE001
            per_batch = []
        if per_batch:
            return max(10.0, sum(per_batch) / len(per_batch) * batches)
        return max(10.0, 35.0 * batches)
    return 0.0
