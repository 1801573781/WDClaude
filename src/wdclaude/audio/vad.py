"""本地 VAD 分片（spec 5.2）：能量阈值切分，静音 ≥1.2s 切句，单片 ≤240s。

时间锚点：每片起止时间即时间锚点（全局毫秒），不依赖 ASR 返回时间戳。
"""
from __future__ import annotations

from dataclasses import dataclass

from wdclaude.video.probe import require_numpy

FRAME_MS = 20            # 能量分析帧长
DEFAULT_NEG_DB = -35.0   # 静音能量阈值（dBFS）


@dataclass
class Segment:
    """一个语音分片（时间锚点 + 音频样本区间）。"""

    index: int
    t0_ms: int
    t1_ms: int
    start_sample: int
    end_sample: int
    text: str = ""

    def to_dict(self) -> dict:
        return {"index": self.index, "t0_ms": self.t0_ms, "t1_ms": self.t1_ms, "text": self.text}


def _frame_db(arr, frame_len: int, np):
    n = len(arr) // frame_len
    if n <= 0:
        return []
    trimmed = arr[: n * frame_len].reshape(n, frame_len)
    rms = np.sqrt((trimmed ** 2).mean(axis=1) + 1e-12)
    return list(20.0 * np.log10(np.maximum(rms, 1e-6)))


def split_segments(
    arr,
    rate: int,
    *,
    merge_gap_ms: int = 1200,
    max_segment_ms: int = 240000,
    min_segment_ms: int = 400,
    neg_db: float = DEFAULT_NEG_DB,
) -> list[Segment]:
    """按能量 VAD 把整段音频切成语音分片。

    策略：
    - 20ms 帧能量 > neg_db 视为语音帧
    - 语音帧之间的静音间隔 < merge_gap_ms 合并为同一句
    - 静音间隔 >= merge_gap_ms 切开
    - 单片超过 max_segment_ms 强制切分（在静音处或硬切）
    """
    np = require_numpy()
    frame_len = int(rate * FRAME_MS / 1000)
    dbs = _frame_db(arr, frame_len, np)
    if not dbs:
        return []
    total_ms = int(len(arr) / rate * 1000)

    voiced = [d > neg_db for d in dbs]
    spans: list[tuple[int, int]] = []   # (start_frame, end_frame)
    start_f = None
    for i, v in enumerate(voiced):
        if v and start_f is None:
            start_f = i
        elif not v and start_f is not None:
            spans.append((start_f, i))
            start_f = None
    if start_f is not None:
        spans.append((start_f, len(voiced)))

    if not spans:
        return []

    # 合并间隔 < merge_gap_ms 的片段
    merged: list[list[int]] = []
    for s, e in spans:
        s_ms, e_ms = s * FRAME_MS, e * FRAME_MS
        if merged:
            prev = merged[-1]
            gap = s_ms - prev[1]
            if gap < merge_gap_ms:
                prev[1] = e_ms
                continue
        merged.append([s_ms, e_ms])

    # 强制切分超长片（优先在静音中点切，找不到则硬切）
    final: list[tuple[int, int]] = []
    for s_ms, e_ms in merged:
        cur = s_ms
        while e_ms - cur > max_segment_ms:
            cut = cur + max_segment_ms
            # 往回找静音帧
            f = cut // FRAME_MS
            found = None
            for back in range(f, max(cur // FRAME_MS, f - 300), -1):
                if back < len(voiced) and not voiced[back]:
                    found = back * FRAME_MS
                    break
            cut_final = found if found and found > cur + 2000 else cut
            final.append((cur, cut_final))
            cur = cut_final
        final.append((cur, e_ms))

    segments: list[Segment] = []
    for idx, (s_ms, e_ms) in enumerate(final, 1):
        if e_ms - s_ms < min_segment_ms and len(final) > 1:
            continue
        s_ms = max(0, min(s_ms, total_ms))
        e_ms = max(s_ms + 1, min(e_ms, total_ms))
        segments.append(
            Segment(
                index=idx,
                t0_ms=s_ms,
                t1_ms=e_ms,
                start_sample=int(s_ms / 1000 * rate),
                end_sample=int(e_ms / 1000 * rate),
            )
        )
    if not segments:
        segments.append(Segment(index=1, t0_ms=0, t1_ms=total_ms,
                                start_sample=0, end_sample=len(arr)))
    return segments
