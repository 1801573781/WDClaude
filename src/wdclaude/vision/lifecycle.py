"""native 模式图像生命周期状态机与视图层降级（spec/multimodal_spec.md 5.3 / 5.4）。

状态机（5.3）：

    注入轮(INJECT) -> 活跃期(ACTIVE, 最近 N 轮) -> 降级(DEGRADED) -> 重看(REINJECT, 回到 ACTIVE)

核心原则：
- 降级 = 历史消息中的图像段在**组装请求时（视图层）**被替换为文本占位符；
  存储层会话记录永不修改，保证可无损恢复
- 占位描述零额外调用：主模型看图轮的回复本身就在上下文中，占位符引用其
  位置即可，不调任何模型
- 策略性降级（image_lifetime_rounds，默认 -1 = 永不）与生存性降级
  （image_evict_on_context_pressure，默认 true）是两个独立配置键（5.4）：
  -1 不豁免生存性降级（上下文水位触发时历史图像段是第一优先牺牲品）
- native 模式下注入轮的图像段同样经过 4.3 预处理管线（分辨率第一杠杆）
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class LifecycleState(str, Enum):
    """图像生命周期状态（5.3 状态机）。"""

    INJECT = "inject"      # 注入轮（当轮消息携带图像段）
    ACTIVE = "active"      # 活跃期（最近 N 轮内，消息保持图像段）
    DEGRADED = "degraded"  # 降级（视图层替换为占位符，可无损恢复）
    REINJECT = "reinject"  # 重看（view_image 触发，回到 ACTIVE）


DEFAULT_LIFETIME_ROUNDS = -1   # multimodal.image_lifetime_rounds，-1 = 永不降级
DEFAULT_EVICT_ON_PRESSURE = True  # multimodal.image_evict_on_context_pressure
DEFAULT_CROP_LIFETIME_ROUNDS = 8  # multimodal.crop_image_lifetime_rounds，view_image 裁剪图寿命（2→8：少改写历史、少断缓存）
DEFAULT_PRESSURE_KEEP_RECENT = 2  # multimodal.pressure_keep_recent_images，压力降级时保留的最近活跃图数
PRESSURE_IMAGE_TOKENS = 1100      # 单张历史图像的粗估 token（与 query_loop 压力估算一致）
PRESSURE_PLACEHOLDER_TOKENS = 40  # 降级占位符的粗估 token


@dataclass
class ImageRecord:
    """会话内一个注入图像的登记项。

    msg_index：图像段所在消息在存储层 api_messages 中的下标（锚点，
    降级仅作用于视图层，存储层永不变动）。
    """

    path: str                  # 原图磁盘绝对路径（重看锚点，D3）
    msg_index: int             # 注入消息下标（存储层，永久有效）
    part_index: int            # 图像段在该消息 content 分段中的下标
    dimensions: str            # "1920x1080"
    injected_round: int        # 注入轮次号
    state: LifecycleState = LifecycleState.INJECT
    last_active_round: int = 0  # 最近一次 ACTIVE/REINJECT 的轮次号
    meta: dict = field(default_factory=dict)
    source: str = "user"         # user（用户上传原图）| crop（view_image 裁剪/定位图）
    lifetime_rounds: int = DEFAULT_LIFETIME_ROUNDS  # 本记录独立寿命，-1=永不策略性降级

    def placeholder_text(self) -> str:
        """降级占位符（5.3）：路径 + 尺寸 + 早期回复引用 + 恢复入口。"""
        return (
            f"[图像已降级] {self.path} ({self.dimensions}) - 完整分析见本会话"
            f"早期助手回复；可用 view_image 恢复视觉输入"
        )


@dataclass
class DegradedSummary:
    """一次视图组装中被降级的图像统计（诊断/日志用）。"""

    degraded: list[str] = field(default_factory=list)
    kept_active: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.degraded)


def _norm_path(path: str) -> str:
    """路径规范化（正斜杠 + 小写），保证登记与重看的路径形态一致。

    图像路径可能来自不同来源：注入走 meta["original_path"]（可能是反斜杠
    原始路径），view_image 参数走正斜杠归一化路径。不统一就比对不上，会导致
    重看（REINJECT）静默失效、降级记录永远匹配不到原图。
    """
    return str(path or "").replace("\\", "/").strip().lower()


class ImageLifecycleManager:
    """native 模式图像生命周期管理器（每会话一个实例）。

    职责：
    - 登记注入图像（INJECT）与注入消息锚点
    - 每轮组装请求时按状态机计算视图：策略性降级（lifetime 轮数）+
      生存性降级（上下文压力，第一优先牺牲品）
    - 重看（REINJECT）：view_image 触发后对应图像回到 ACTIVE
    - 存储层 api_messages 永不修改（视图层 copy 后替换，5.3）
    """

    def __init__(
        self,
        *,
        lifetime_rounds: int = DEFAULT_LIFETIME_ROUNDS,
        evict_on_pressure: bool = DEFAULT_EVICT_ON_PRESSURE,
        crop_lifetime_rounds: int = DEFAULT_CROP_LIFETIME_ROUNDS,
        pressure_keep_recent: int = DEFAULT_PRESSURE_KEEP_RECENT,
    ) -> None:
        self.lifetime_rounds = lifetime_rounds
        self.evict_on_pressure = evict_on_pressure
        self.crop_lifetime_rounds = int(crop_lifetime_rounds)
        self.pressure_keep_recent = max(0, int(pressure_keep_recent))
        self._records: list[ImageRecord] = []
        self._round_counter = 0
        self._pressure_signal = False
        self._pressure_free_tokens: int | None = None  # None=旧行为（全部历史降级）
        self._pending_inject_msg: int | None = None  # 注入当轮豁免标记（一次性）
        self._degraded_by_pressure: set[int] = set()  # msg_index 集合
        # 恢复闸门：只有水位足够低（远低于降级触发点）才允许把降级的图恢复回来，
        # 否则会出现「降级→水位回落→恢复→再超线」的每两轮抖动
        self._restore_allowed = False

    # ------------------------------------------------------------------
    # 轮次推进
    # ------------------------------------------------------------------
    def advance_round(self) -> int:
        """推进一轮（每轮组装请求前调用一次），返回当前轮次号。"""
        self._round_counter += 1
        # 策略性降级判定（5.4）：每条记录按自己的寿命判断（原图默认 -1 永不；
        # view_image 裁剪图短寿命）。-1 或 0 = 永不策略性降级
        for rec in self._records:
            if rec.state not in (LifecycleState.ACTIVE, LifecycleState.INJECT):
                continue
            eff = int(rec.lifetime_rounds if rec.lifetime_rounds is not None else -1)
            if eff > 0 and (self._round_counter - rec.last_active_round) > eff:
                rec.state = LifecycleState.DEGRADED
        return self._round_counter

    def reset(self) -> None:
        """清空登记与计数（新会话 / 上下文重置时调用）。"""
        self._records.clear()
        self._round_counter = 0
        self._pressure_signal = False
        self._pressure_free_tokens = None
        self._pending_inject_msg = None
        self._degraded_by_pressure.clear()
        self._restore_allowed = False

    def set_restore_allowed(self, allowed: bool) -> None:
        """恢复闸门：仅当水位足够低时才允许把降级图像恢复回来。

        否则会出现「降到目标水位 → 水位回落一点 → 恢复 → 再超 90%」的抖动，
        每两轮改写一次历史（缓存前缀被打断两次）。
        """
        self._restore_allowed = bool(allowed)

    def set_context_pressure(self, pressure: bool, free_tokens: int | None = None) -> None:
        """上下文水位信号（5.4 生存性降级）。

        pressure=True 且 evict_on_pressure 时，下一轮视图组装按需降级历史
        图像段（可无损恢复）。free_tokens 指定需要释放的估算 token 数：
        - 给定整数（>=0）：从最旧的活跃历史图开始降级，达到目标即停，并保留
          最近 pressure_keep_recent 张活跃图（只降到够用）
        - None：旧行为，降级全部可牺牲的历史图像
        -1（永不策略性降级）不豁免此项。
        """
        self._pressure_signal = bool(pressure)
        self._pressure_free_tokens = (
            None if free_tokens is None else max(0, int(free_tokens))
        )

    # ------------------------------------------------------------------
    # 登记
    # ------------------------------------------------------------------
    def register_inject(
        self,
        path: str,
        msg_index: int,
        part_index: int,
        dimensions: str,
        source: str = "user",
    ) -> ImageRecord:
        """登记注入轮图像（INJECT）并进入活跃期（ACTIVE）。

        source 决定独立寿命：
        - user：用户上传原图，继承全局 image_lifetime_rounds（默认 -1 永不）
        - crop：view_image 工具产生的裁剪/定位图，使用 crop_lifetime_rounds
          （默认 2，短寿命，降到够用前只在末尾附近打断缓存）
        """
        src = "crop" if str(source or "").strip().lower() == "crop" else "user"
        life = self.crop_lifetime_rounds if src == "crop" else self.lifetime_rounds
        rec = ImageRecord(
            path=_norm_path(path),
            msg_index=msg_index,
            part_index=part_index,
            dimensions=dimensions or "unknown",
            injected_round=self._round_counter,
            state=LifecycleState.ACTIVE,
            last_active_round=self._round_counter,
            source=src,
            lifetime_rounds=int(life if life is not None else -1),
        )
        self._records.append(rec)
        self._degraded_by_pressure.discard(msg_index)
        self._pending_inject_msg = msg_index  # 注入当轮豁免（仅下一次 render_view）
        return rec

    def mark_reinject(self, path: str) -> bool:
        """重看（REINJECT -> ACTIVE，5.3）：view_image 恢复视觉输入。

        重看后重新计时（last_active_round 刷新为当前轮），再次进入活跃期。
        """
        for rec in self._records:
            if rec.path == _norm_path(path) and rec.state == LifecycleState.DEGRADED:
                rec.state = LifecycleState.ACTIVE
                rec.last_active_round = self._round_counter
                self._degraded_by_pressure.discard(rec.msg_index)
                self._pending_inject_msg = rec.msg_index  # 重看当轮同样豁免降级
                return True
        return False

    # ------------------------------------------------------------------
    # 锚点重排（上下文压缩后调用）
    # ------------------------------------------------------------------
    def reanchor(self, index_map: list) -> None:
        """压缩后重排锚点：index_map[新下标] = 旧下标（-1 表示新生成的摘要消息）。

        上下文压缩会重排消息列表（早期消息被摘要掉），msg_index 锚点必须同步，
        否则后续降级会把占位符替换到错误的消息位置。所在消息已被压缩掉的
        图像记录直接丢弃（图像本身已不在历史里，无需再登记）。
        """
        old_to_new: dict = {}
        for new_i, old_i in enumerate(index_map or []):
            if isinstance(old_i, int) and old_i >= 0:
                old_to_new[old_i] = new_i
        if not old_to_new:
            return
        kept: list = []
        for rec in self._records:
            new_i = old_to_new.get(rec.msg_index)
            if new_i is None:
                continue  # 所在消息已被压缩掉：登记项作废
            rec.msg_index = new_i
            kept.append(rec)
        self._records = kept
        # 压力降级集合同样按新下标重建
        self._degraded_by_pressure = {
            old_to_new[i] for i in self._degraded_by_pressure if i in old_to_new
        }
        if self._pending_inject_msg is not None:
            self._pending_inject_msg = old_to_new.get(self._pending_inject_msg)


    # ------------------------------------------------------------------
    # 视图层渲染（组装请求时，存储层永不变动）
    # ------------------------------------------------------------------
    def render_view(self, api_messages: list[dict]) -> tuple[list[dict], DegradedSummary]:
        """渲染请求视图：对存储层消息做深拷贝后替换应降级的图像段。

        - 策略性降级：advance_round 已标记 DEGRADED 的记录
        - 生存性降级：_pressure_signal 且 evict_on_pressure 时，历史
          图像段（非本轮注入）第一优先牺牲，标记 DEGRADED
        - 图像段（type=image_url）按段下标精确替换为 {"type":"text","text":占位符}
        - 无任何需替换的图像段时不复制消息列表（零开销快速路径，纯文本会话无感）
        """
        summary = DegradedSummary()
        if self._pressure_signal and self.evict_on_pressure:
            # 可牺牲候选：活跃的历史图（本轮注入的 pending 除外）
            pending0 = self._pending_inject_msg
            candidates = [
                rec for rec in self._records
                if rec.state in (LifecycleState.ACTIVE, LifecycleState.INJECT)
                and not (pending0 is not None and rec.msg_index == pending0)
            ]
            candidates.sort(key=lambda r: (r.injected_round, r.msg_index, r.part_index))
            if self._pressure_free_tokens is None:
                # 旧行为：降级全部历史图像
                for rec in candidates:
                    rec.state = LifecycleState.DEGRADED
                    self._degraded_by_pressure.add(rec.msg_index)
            else:
                # 只降到够用：保留最近 pressure_keep_recent 张活跃图，
                # 从最旧的开始降，累计释放达到 free_tokens 即停
                keep = self.pressure_keep_recent
                droppable = candidates[:-keep] if keep > 0 and len(candidates) > keep else []
                need = int(self._pressure_free_tokens)
                freed = 0
                # need <= 0 说明本轮无需再腾空间（水位已达标）：不能顺手再降一张，
                # 否则会变成「每轮掉一两张」的慢性失血
                for rec in droppable if need > 0 else []:
                    rec.state = LifecycleState.DEGRADED
                    self._degraded_by_pressure.add(rec.msg_index)
                    freed += max(
                        0, PRESSURE_IMAGE_TOKENS - PRESSURE_PLACEHOLDER_TOKENS
                    )
                    if freed >= need:
                        break
        elif (not self._pressure_signal and self._restore_allowed
              and self._degraded_by_pressure):
            # 压力解除且水位已足够低：恢复此前因「生存性降级」被替换的图像（可逆）
            for rec in self._records:
                if (
                    rec.msg_index in self._degraded_by_pressure
                    and rec.state == LifecycleState.DEGRADED
                ):
                    rec.state = LifecycleState.ACTIVE
                    rec.last_active_round = self._round_counter
            self._degraded_by_pressure.clear()

        pending = self._pending_inject_msg
        applicable = [
            rec for rec in self._records
            if rec.state == LifecycleState.DEGRADED
            and not (pending is not None and rec.msg_index == pending)
        ]
        if not applicable:
            for rec in self._records:
                if rec.state in (
                    LifecycleState.ACTIVE,
                    LifecycleState.INJECT,
                    LifecycleState.REINJECT,
                ):
                    summary.kept_active.append(rec.path)
            self._pressure_signal = False
            self._pressure_free_tokens = None
            self._pending_inject_msg = None
            return api_messages, summary

        view = copy.deepcopy(api_messages)
        for rec in self._records:
            if rec.state != LifecycleState.DEGRADED:
                summary.kept_active.append(rec.path)
                continue
            if pending is not None and rec.msg_index == pending:
                # 注入当轮豁免（保证当轮请求可看图）；下轮起正常参与降级
                summary.kept_active.append(rec.path)
                continue
            msg = view[rec.msg_index] if rec.msg_index < len(view) else None
            if msg is None or not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            if 0 <= rec.part_index < len(content):
                part = content[rec.part_index]
                if isinstance(part, dict) and part.get("type") in ("image_url", "input_image"):
                    content[rec.part_index] = {
                        "type": "text",
                        "text": rec.placeholder_text(),
                    }
            summary.degraded.append(rec.path)
        self._pressure_signal = False  # 消费一次性压力信号
        self._pressure_free_tokens = None
        self._pending_inject_msg = None  # 豁免仅作用于注入后的首次组装
        return view, summary

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    @property
    def records(self) -> list[ImageRecord]:
        return list(self._records)

    def record_for_path(self, path: str) -> ImageRecord | None:
        target = _norm_path(path)
        for rec in self._records:
            if rec.path == target:
                return rec
        return None

    @property
    def active_count(self) -> int:
        return sum(
            1
            for r in self._records
            if r.state in (LifecycleState.ACTIVE, LifecycleState.INJECT)
        )


# ----------------------------------------------------------------------
# 视图工具
# ----------------------------------------------------------------------
_IMAGE_URL_PATTERN = "image_url"


def _message_has_image(msg: dict) -> bool:
    content = msg.get("content")
    if not isinstance(content, list):
        return False
    return any(isinstance(p, dict) and p.get("type") == _IMAGE_URL_PATTERN for p in content)


# ----------------------------------------------------------------------
# 消息构造（5.2 native 注入轮消息格式）
# ----------------------------------------------------------------------
def build_native_user_message(
    text: str,
    image_paths: list[Path | str],
    *,
    detail: str = "auto",
    image_parts: list[dict] | None = None,
) -> dict:
    """构造 native 模式注入轮 user 消息（5.2 分段格式）。

    - 仅 user 角色消息允许携带图像段（system/assistant 保持纯文本）
    - 注入顺序：图像段在前、指令文字段在后（同 4.7 原理）
    - image_parts：预构造的图像段列表（来自 handler.to_content_part），
      缺省时按 data URL 现场构造
    """
    parts: list[dict] = []
    if image_parts:
        parts.extend(image_parts)
    else:
        from wdclaude.vision.vision_client import VisionClient

        parts = [VisionClient.image_content_part(p, detail=detail) for p in image_paths]
    parts.append({"type": "text", "text": text or ""})
    return {"role": "user", "content": parts}


def build_native_tool_result(
    text: str,
    image_paths: list[Path | str],
    *,
    detail: str = "auto",
) -> dict:
    """构造 native 模式工具结果消息（6.3）：特写图作为图像段附加返回。"""
    from wdclaude.vision.vision_client import VisionClient

    parts: list[dict] = [
        {"type": "text", "text": text},
    ]
    parts.extend(VisionClient.image_content_part(p, detail=detail) for p in image_paths)
    return {"role": "user", "content": parts}
