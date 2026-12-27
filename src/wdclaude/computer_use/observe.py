"""观测模型（Computer Use，设计稿第三章）。

职责（全部在 L1 主进程内，纯计算、不碰 COM）：
1. 树摘要压缩：深度/节点双上限、单行压缩、值域截断、剪枝标记
2. 增量对比：第二次及以后优先输出与上一帧的差异（新增/删除/属性变化）
3. ref 表生命周期：ref 仅在「会话 + 观察快照」作用域内有效，
   每次观察发新表；过期 ref 显式返回 stale_ref，不做静默猜测
4. 截图策略：最长边上限、质量上限、上下文中只保留最近 N 帧图像，
   更早的帧被替换为一行文字摘要

本模块只做「结构表达与预算控制」，不修改主循环历史管理（设计稿 3.4）。
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 默认压缩参数（可由 config.yaml computer_use 段覆盖）
DEFAULT_TREE_DEPTH = 6
DEFAULT_TREE_NODES = 200
DEFAULT_VALUE_MAX_CHARS = 80
DEFAULT_SCREENSHOT_LONG_EDGE = 1280
DEFAULT_KEEP_IMAGE_FRAMES = 2

# 判定「无名称纯装饰容器」的角色：被省略时仍保留其子树（分叉多者优先保留）
_DECORATIVE_ROLES = frozenset({
    "pane", "group", "custom", "panecontrol", "groupcontrol",
})


def _short(value: Any, max_chars: int = DEFAULT_VALUE_MAX_CHARS) -> str:
    """值域截断：超长文本标记省略（设计稿 3.2）。"""
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    if len(text) > max_chars:
        return text[: max(0, max_chars - 1)] + "…"
    return text


def _fmt_bounds(bounds: Any) -> str:
    """bounds 统一成 [x,y,w,h] 的紧凑文本；非法值返回 ?。"""
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        return "?"
    try:
        x, y, w, h = (int(v) for v in bounds)
    except (TypeError, ValueError):
        return "?"
    return f"[{x},{y},{w},{h}]"


def node_id_of(node: Dict[str, Any]) -> str:
    """节点稳定标识：优先用辅助进程给出的 runtime_id/node_id。"""
    for key in ("node_id", "runtime_id", "id", "ref"):
        v = node.get(key)
        if v is not None and str(v) != "":
            return str(v)
    # 兜底：角色 + 名称 + bounds 的哈希（同帧稳定即可）
    raw = "|".join([
        str(node.get("role", "")),
        str(node.get("name", "")),
        _fmt_bounds(node.get("bounds")),
    ])
    return "n" + hashlib.md5(raw.encode("utf-8")).hexdigest()[:10]


# ------------------------------------------------------------------
# ref 表（会话 + 快照作用域）
# ------------------------------------------------------------------
class RefTable:
    """ref 表管理器。

    - 每次观察（observe / query_elements）产生一代快照，旧 ref 全部失效
    - ref 文本形如 e12，只对产生它的那一帧有效
    - 解析过期 ref 返回 stale_ref（不猜、不模糊匹配）
    """

    def __init__(self):
        self._generation = 0
        self._ref_to_node: Dict[str, str] = {}
        self._node_to_ref: Dict[str, str] = {}
        self._node_meta: Dict[str, Dict[str, Any]] = {}
        self._seq = 0

    @property
    def generation(self) -> int:
        return self._generation

    def reset(self, reason: str = "") -> None:
        """清空全部 ref（辅助进程重启 / 任务终止时调用）。"""
        self._generation += 1
        self._ref_to_node.clear()
        self._node_to_ref.clear()
        self._node_meta.clear()
        self._seq = 0

    def new_snapshot(self, nodes: Iterable[Dict[str, Any]]) -> Dict[str, str]:
        """以一组节点开启新一代快照，返回 {ref: node_id}。"""
        self._generation += 1
        self._ref_to_node.clear()
        self._node_to_ref.clear()
        self._node_meta.clear()
        self._seq = 0
        ref_map: Dict[str, str] = {}
        for node in nodes:
            nid = node_id_of(node)
            ref = f"e{self._seq + 1}"
            self._seq += 1
            self._ref_to_node[ref] = nid
            self._node_to_ref[nid] = ref
            self._node_meta[nid] = dict(node)
            ref_map[ref] = nid
        return ref_map

    def resolve(self, ref: str) -> Tuple[Optional[str], Optional[str]]:
        """解析 ref。

        Returns:
            (node_id, error_code)：成功时 error_code 为 None；
            失败时 node_id 为 None，error_code 为 "stale_ref"。
        """
        if not ref:
            return None, "stale_ref"
        nid = self._ref_to_node.get(str(ref))
        if nid is None:
            return None, "stale_ref"
        return nid, None

    def meta_of(self, ref: str) -> Optional[Dict[str, Any]]:
        """取 ref 对应的节点元信息（用于密码框/模式校验）。"""
        nid = self._ref_to_node.get(str(ref))
        if nid is None:
            return None
        return self._node_meta.get(nid)

    def ref_of(self, node_id: str) -> Optional[str]:
        return self._node_to_ref.get(node_id)

    def size(self) -> int:
        return len(self._ref_to_node)


# ------------------------------------------------------------------
# 树摘要压缩
# ------------------------------------------------------------------
class TreeCompressor:
    """UIA 树 -> 紧凑单行摘要（设计稿 3.2）。

    策略：
    - 深度/节点数双上限；超限时保留「分叉多」的子树并标记被剪枝分支
    - 每个节点一行：ref + 角色 + 名称 + 可用模式 + bounds + 状态
    - 省略无名称的纯装饰容器（其子树提上一级并保留）
    - 值域截断
    """

    def __init__(self, max_depth: int = DEFAULT_TREE_DEPTH,
                 max_nodes: int = DEFAULT_TREE_NODES,
                 value_max_chars: int = DEFAULT_VALUE_MAX_CHARS):
        self.max_depth = max(1, int(max_depth))
        self.max_nodes = max(1, int(max_nodes))
        self.value_max_chars = max(16, int(value_max_chars))

    @staticmethod
    def _children_of(node: Dict[str, Any]) -> List[Dict[str, Any]]:
        children = node.get("children")
        if isinstance(children, list):
            return [c for c in children if isinstance(c, dict)]
        return []

    @staticmethod
    def _breadth_score(node: Dict[str, Any], depth: int = 0, limit: int = 3) -> int:
        """子树分叉度评分：用于节点预算被耗尽时挑选保留分支。"""
        if depth >= limit:
            return 0
        children = TreeCompressor._children_of(node)
        score = len(children)
        for c in children[:8]:
            score += TreeCompressor._breadth_score(c, depth + 1, limit)
        return score

    def _prune(self, nodes: List[Dict[str, Any]], remaining: int) -> Tuple[List[Dict[str, Any]], int]:
        """按分叉度挑选保留节点，返回 (保留列表, 剪枝数量)。"""
        if remaining <= 0:
            return [], len(nodes)
        if len(nodes) <= remaining:
            return nodes, 0
        ranked = sorted(
            enumerate(nodes),
            key=lambda item: (-TreeCompressor._breadth_score(item[1]), item[0]),
        )
        keep_idx = {idx for idx, _ in ranked[:remaining]}
        kept = [n for i, n in enumerate(nodes) if i in keep_idx]
        return kept, len(nodes) - len(kept)

    def _line_of(self, node: Dict[str, Any], ref: Optional[str], depth: int) -> str:
        role = str(node.get("role") or node.get("control_type") or "Unknown")
        name = _short(node.get("name"), self.value_max_chars)
        patterns = node.get("patterns") or node.get("available_patterns") or []
        if isinstance(patterns, (list, tuple)):
            pat_text = "/".join(str(p).lower() for p in patterns if str(p).strip())
        else:
            pat_text = str(patterns)
        flags: List[str] = []
        if node.get("enabled") is False:
            flags.append("disabled")
        if node.get("visible") is False:
            flags.append("hidden")
        if node.get("is_password") or node.get("isPassword"):
            flags.append("password")
        if node.get("pruned"):
            flags.append("pruned")
        status = (" " + ",".join(flags)) if flags else ""
        ref_text = ref or "-"
        indent = "  " * min(depth, 8)
        return (
            f"{indent}{ref_text} {role} \"{name}\" "
            f"[{pat_text or '-'}] {_fmt_bounds(node.get('bounds'))}{status}"
        )

    @staticmethod
    def _is_decorative(node: Dict[str, Any]) -> bool:
        """无名称、无模式、不可交互的装饰性容器。"""
        role = str(node.get("role") or node.get("control_type") or "").lower()
        name = str(node.get("name") or "").strip()
        patterns = node.get("patterns") or node.get("available_patterns") or []
        return (not name) and (not patterns) and role in _DECORATIVE_ROLES

    def compress(self, roots: List[Dict[str, Any]] | Dict[str, Any],
                 ref_table: Optional[RefTable] = None) -> Tuple[List[str], List[Dict[str, Any]], bool]:
        """压缩树。

        Returns:
            (lines, flat_nodes, truncated)
            lines: 可直接注入模型的摘要行
            flat_nodes: 参与本次压缩的节点扁平列表（供 ref 表登记）
            truncated: 是否发生剪枝/截断
        """
        if isinstance(roots, dict):
            roots = [roots]
        roots = [r for r in (roots or []) if isinstance(r, dict)]

        lines: List[str] = []
        flat: List[Dict[str, Any]] = []
        budget = {"left": self.max_nodes, "truncated": False}

        def walk(nodes: List[Dict[str, Any]], depth: int) -> None:
            if depth > self.max_depth or not nodes:
                if nodes:
                    budget["truncated"] = True
                return
            kept, pruned_cnt = self._prune(nodes, budget["left"])
            if pruned_cnt:
                budget["truncated"] = True
            if pruned_cnt:
                # 追加一条剪枝提示行，告知模型可定向 query_elements
                lines.append("  " * depth + f"...（剪枝 {pruned_cnt} 个节点，可用 cua_query_elements 定向查询）")
            for node in kept:
                if budget["left"] <= 0:
                    budget["truncated"] = True
                    return
                nid = node_id_of(node)
                ref = ref_table.ref_of(nid) if ref_table is not None else node.get("ref")
                if isinstance(ref, str) and ref.startswith("e"):
                    # ref 已由辅助进程给出时，重排为当前快照 ref
                    pass

                children = self._children_of(node)
                if self._is_decorative(node) and children:
                    # 省略装饰容器本身，直接展开子树（深度不变）
                    walk(children, depth)
                    continue

                budget["left"] -= 1
                flat.append(node)
                lines.append(self._line_of(node, ref, depth))
                if children:
                    walk(children, depth + 1)

        walk(roots, 0)
        return lines, flat, budget["truncated"]


# ------------------------------------------------------------------
# 增量对比
# ------------------------------------------------------------------
class TreeDiffer:
    """帧间增量对比（设计稿 3.2 增量模式）。

    只做「同窗口、上一帧 vs 当前帧」的节点级 diff：新增 / 删除 / 属性变化。
    首次观察（无上一帧）时返回 None，由调用方走全量摘要。
    """

    _WATCH_KEYS = ("role", "name", "patterns", "bounds", "enabled", "visible")

    def __init__(self):
        self._last: Dict[int, Dict[str, Dict[str, Any]]] = {}  # window_id -> {node_id: node}

    def reset(self, window_id: Optional[int] = None) -> None:
        if window_id is None:
            self._last.clear()
        else:
            self._last.pop(int(window_id), None)

    def diff(self, window_id: int, nodes: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """计算增量。返回 None 表示没有上一帧可比。"""
        wid = int(window_id)
        current = {node_id_of(n): n for n in nodes if isinstance(n, dict)}
        previous = self._last.get(wid)
        self._last[wid] = current
        if previous is None:
            return None

        added = [nid for nid in current if nid not in previous]
        removed = [nid for nid in previous if nid not in current]
        changed: List[Dict[str, Any]] = []
        for nid, node in current.items():
            old = previous.get(nid)
            if old is None:
                continue
            diffs = {}
            for key in self._WATCH_KEYS:
                if old.get(key) != node.get(key):
                    diffs[key] = {"from": old.get(key), "to": node.get(key)}
            if diffs:
                changed.append({"node_id": nid, "diffs": diffs, "node": node})

        return {
            "added": added,
            "removed": removed,
            "changed": changed,
            "unchanged": len(current) - len(added) - len(changed),
        }


def format_diff(diff: Optional[Dict[str, Any]], ref_table: Optional[RefTable] = None,
                max_items: int = 60) -> str:
    """把 diff 结构渲染为精简文本（节省 token 的增量摘要）。"""
    if diff is None:
        return ""
    lines: List[str] = []
    added = diff.get("added") or []
    removed = diff.get("removed") or []
    changed = diff.get("changed") or []
    lines.append(
        f"[增量] 新增 {len(added)}，删除 {len(removed)}，变化 {len(changed)}，"
        f"未变 {diff.get('unchanged', 0)}"
    )
    shown = 0
    for nid in added[:max_items]:
        ref = ref_table.ref_of(nid) if ref_table else None
        lines.append(f"  + {ref or nid}")
        shown += 1
    for nid in removed[:max_items]:
        lines.append(f"  - {nid}")
        shown += 1
    for item in changed[:max_items]:
        nid = item.get("node_id")
        ref = ref_table.ref_of(nid) if ref_table else None
        keys = ",".join(sorted((item.get("diffs") or {}).keys()))
        lines.append(f"  ~ {ref or nid} ({keys})")
        shown += 1
    if shown >= max_items:
        lines.append("  ...（增量明细已截断）")
    return "\n".join(lines)


# ------------------------------------------------------------------
# 截图预算（上下文只保留最近 N 帧图像）
# ------------------------------------------------------------------
class ScreenshotBudget:
    """截图预算与历史帧裁剪（设计稿 3.4）。

    约定：
    - 单帧最长边上限（配置 max_long_edge_px）：超限时按比例缩到上限内
    - 上下文只保留最近 keep_frames 帧图像；更早的帧替换为一行文字摘要
    - 本模块只负责「记录与生成占位摘要」，实际替换由 provider 在组装
      content 时执行（不动主循环历史管理）
    """

    def __init__(self, keep_frames: int = DEFAULT_KEEP_IMAGE_FRAMES,
                 max_long_edge: int = DEFAULT_SCREENSHOT_LONG_EDGE):
        self.keep_frames = max(1, int(keep_frames))
        self.max_long_edge = max(320, int(max_long_edge))
        self._frames: List[Dict[str, Any]] = []

    @property
    def frames(self) -> List[Dict[str, Any]]:
        return list(self._frames)

    def reset(self) -> None:
        self._frames.clear()

    def record(self, data_url: str, width: int = 0, height: int = 0,
               label: str = "", step: int = 0) -> Dict[str, Any]:
        """登记一帧截图（索引 + 摘要文本）。"""
        entry = {
            "index": len(self._frames) + 1,
            "data_url": data_url,
            "width": width,
            "height": height,
            "label": label or f"第 {len(self._frames) + 1} 步",
            "step": step,
        }
        self._frames.append(entry)
        return entry

    def summary_line(self, entry: Dict[str, Any]) -> str:
        """更早帧被替换成的一行文字摘要。"""
        label = entry.get("label") or f"第 {entry.get('index')} 步"
        extra = []
        if entry.get("width") and entry.get("height"):
            extra.append(f"{entry['width']}x{entry['height']}")
        suffix = f"（{'，'.join(extra)}）" if extra else ""
        return f"[截图已省略] {label} 的界面截图{suffix}"

    def recent_frames(self) -> List[Dict[str, Any]]:
        """最近要保留为图像的 N 帧。"""
        if not self._frames:
            return []
        return self._frames[-self.keep_frames:]

    def evicted_summaries(self) -> List[str]:
        """需要被替换成文字摘要的更早帧。"""
        if len(self._frames) <= self.keep_frames:
            return []
        return [self.summary_line(e) for e in self._frames[:-self.keep_frames]]


def downscale_data_url(data_url: str, max_long_edge: int = DEFAULT_SCREENSHOT_LONG_EDGE,
                       jpeg_quality: int = 75) -> str:
    """把 data URL 缩到最长边上限内（依赖 Pillow，缺失时原样返回）。

    该函数是「辅助进程外的最后一道保险」：正常情况下缩放已在 L3 完成，
    此处只处理替身/回放数据与配置调小后的二次缩放。
    """
    if not data_url or not isinstance(data_url, str):
        return data_url
    if not data_url.startswith("data:image/"):
        return data_url
    try:
        from PIL import Image  # type: ignore
        import io
    except Exception:
        return data_url
    try:
        head, b64 = data_url.split(",", 1)
        raw = base64.b64decode(b64)
        img = Image.open(io.BytesIO(raw))
        long_edge = max(img.size)
        if long_edge > max_long_edge:
            scale = max_long_edge / float(long_edge)
            new_size = (max(1, int(img.size[0] * scale)), max(1, int(img.size[1] * scale)))
            img = img.resize(new_size, Image.LANCZOS)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=max(30, min(95, int(jpeg_quality))))
        out = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{out}"
    except Exception:
        return data_url


def save_debug_screenshot(data_url: str, directory: Path, name: str = "frame") -> Optional[str]:
    """调试开关下的截图落盘（默认不落，敏感标注）。返回落盘路径或 None。"""
    if not data_url or not isinstance(data_url, str) or "," not in data_url:
        return None
    try:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        _, b64 = data_url.split(",", 1)
        target = directory / f"{name}.jpg"
        target.write_bytes(base64.b64decode(b64))
        return str(target)
    except Exception:
        return None


# ------------------------------------------------------------------
# 观察结果组装
# ------------------------------------------------------------------
class ObservationAssembler:
    """把辅助进程 observe 结果组装成「树摘要文本 + 截图」的双通道观测。"""

    def __init__(self, compressor: Optional[TreeCompressor] = None,
                 differ: Optional[TreeDiffer] = None,
                 budget: Optional[ScreenshotBudget] = None):
        self.compressor = compressor or TreeCompressor()
        self.differ = differ or TreeDiffer()
        self.budget = budget or ScreenshotBudget()
        self.ref_table = RefTable()

    def reset(self, window_id: Optional[int] = None) -> None:
        """辅助进程重启 / 会话结束时清空会话状态（ref 表作废）。"""
        self.ref_table.reset("reset")
        if window_id is None:
            self.differ.reset()
            self.budget.reset()
        else:
            self.differ.reset(window_id)

    def assemble(self, window: Dict[str, Any], tree: Optional[List[Dict[str, Any]]],
                 screenshot: Optional[Dict[str, Any]] = None,
                 modal_windows: Optional[List[Dict[str, Any]]] = None,
                 tree_degraded: bool = False,
                 incremental: bool = True) -> Dict[str, Any]:
        """组装一次观察。

        Returns:
            {
              "window_id": int,
              "summary": str,          # 纯文本观测摘要（注入模型）
              "nodes": list,           # 本次参与快照的节点（含 ref 映射）
              "ref_map": dict,         # {ref: node_id}
              "screenshot": dict|None, # {data_url, width, height}
              "modal_windows": list,
              "truncated": bool,
              "tree_degraded": bool,
              "snapshot_hash": str,
            }
        """
        wid = int(window.get("window_id") or window.get("id") or 0)
        nodes_flat: List[Dict[str, Any]] = []

        # 以本帧树重建 ref 快照（旧 ref 全部失效）
        if tree:
            # 先扁平化收集（ref 表按扁平清单登记，保证 ref 与节点一一对应）
            stack = list(tree)
            while stack:
                node = stack.pop(0)
                if isinstance(node, dict):
                    nodes_flat.append(node)
                    stack.extend([c for c in (node.get("children") or []) if isinstance(c, dict)])
        ref_map = self.ref_table.new_snapshot(nodes_flat)

        lines: List[str] = []
        header = (
            f"# 窗口 {wid} 「{_short(window.get('title'), 60)}」 "
            f"进程={window.get('process', '?')} "
            f"矩形={_fmt_bounds(window.get('rect'))}"
        )
        lines.append(header)
        if modal_windows:
            titles = ", ".join(
                f"「{_short(w.get('title'), 40)}」" for w in modal_windows if isinstance(w, dict)
            )
            lines.append(f"[弹窗] 检测到 {len(modal_windows)} 个弹窗/模态窗口：{titles}")
        if tree_degraded:
            lines.append("[降级] 该窗口 UIA 树读取超时/不可用，本次仅提供截图观测")

        truncated = False
        flat: List[Dict[str, Any]] = []
        if tree:
            summary_lines, flat, truncated = self.compressor.compress(tree, self.ref_table)
            diff_text = ""
            if incremental:
                diff = self.differ.diff(wid, flat)
                diff_text = format_diff(diff, self.ref_table)
            if diff_text:
                lines.append(diff_text)
            else:
                lines.append("[UIA 树摘要]")
            lines.extend(summary_lines)
        elif not tree_degraded:
            lines.append("[UIA 树摘要] 该窗口未返回可枚举节点")

        screenshot_out = None
        if screenshot and isinstance(screenshot, dict):
            data_url = screenshot.get("data_url") or ""
            if data_url:
                entry = self.budget.record(
                    data_url,
                    width=int(screenshot.get("width") or 0),
                    height=int(screenshot.get("height") or 0),
                    label=f"窗口 {wid} 当前帧",
                )
                screenshot_out = {
                    "data_url": data_url,
                    "width": entry.get("width", 0),
                    "height": entry.get("height", 0),
                }
                evicted = self.budget.evicted_summaries()
                if evicted:
                    lines.append("")
                    lines.extend(evicted)

        summary = "\n".join(lines).strip()
        snapshot_hash = hashlib.md5(
            (summary + "|" + (screenshot_out or {}).get("data_url", "")[:64]).encode("utf-8")
        ).hexdigest()
        return {
            "window_id": wid,
            "summary": summary,
            "nodes": flat,
            "ref_map": ref_map,
            "screenshot": screenshot_out,
            "modal_windows": modal_windows or [],
            "truncated": truncated,
            "tree_degraded": bool(tree_degraded),
            "snapshot_hash": snapshot_hash,
        }
