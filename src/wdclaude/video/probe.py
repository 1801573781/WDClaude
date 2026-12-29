"""第一层：统一时间轴（spec/video_audio_spec.md 第 4 章）。

用 PyAV 读流信息；一切时间归一化到「视频第一帧 = 0ms」的坐标系：
- 所有时间戳取 PTS × time_base，不用「帧号 ÷ 帧率」（屏幕录制多为可变帧率）
- 音频分片时间 = 音频流内时间 + 音轨起点偏移 - 视频起点偏移
- 时间锚点由我们自己控制，不依赖任何厂商返回时间戳的保证

依赖惰性导入：av / numpy 缺失时抛 VideoDependencyError（明确报错）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

VIDEO_EXTENSIONS = (".mp4", ".mkv", ".webm", ".mov")
AUDIO_EXTENSIONS = (".wav", ".mp3", ".m4a", ".flac", ".ogg")

# 时间轴毫秒 → 「MM:SS.s」锚点文本（如 00:12.3）
def fmt_ts(ms: int) -> str:
    ms = max(0, int(ms))
    total = ms / 1000.0
    minutes = int(total // 60)
    seconds = total - minutes * 60
    return f"{minutes:02d}:{seconds:04.1f}"


class VideoDependencyError(RuntimeError):
    """PyAV / numpy 等可选依赖缺失（由配置驱动，缺依赖明确报错而非静默失败）。"""


def require_av():
    """惰性导入 PyAV；缺失时抛 VideoDependencyError。"""
    try:
        import av  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise VideoDependencyError(
            "处理视频需要 PyAV，但当前环境未安装。请执行：pip install av"
            "（或 pip install wdclaude[video]）后重试。"
        ) from exc
    return av


def require_numpy():
    """惰性导入 numpy；缺失时抛 VideoDependencyError。"""
    try:
        import numpy  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise VideoDependencyError(
            "处理视频帧需要 numpy，但当前环境未安装。请执行：pip install numpy 后重试。"
        ) from exc
    return numpy


@dataclass
class StreamInfo:
    """视频流信息（已归一化到视频原点坐标系）。"""

    path: str
    duration_ms: int = 0
    video_stream_index: int | None = None
    width: int = 0
    height: int = 0
    fps: float = 0.0
    vfr: bool = False                       # 帧间隔波动超过 15% 视为可变帧率
    video_start_ms: int = 0                 # 视频流起点（ms）
    has_audio: bool = False
    audio_stream_index: int | None = None
    audio_start_ms: int = 0                 # 音轨起点（ms，相对容器）
    audio_offset_ms: int = 0                # 音轨相对视频原点的偏移
    audio_rate: int = 0
    audio_channels: int = 0
    meta: dict = field(default_factory=dict)

    def to_text(self) -> str:
        """video_info 工具返回的文本概要。"""
        lines = [
            f"视频: {self.path}",
            f"时长: {fmt_ts(self.duration_ms)} ({self.duration_ms} ms), "
            f"分辨率 {self.width}x{self.height}, 帧率 {self.fps:.2f}"
            + ("（可变帧率）" if self.vfr else ""),
            f"音轨: {'有' if self.has_audio else '无'}"
            + (f"（{self.audio_rate}Hz {self.audio_channels}声道，偏移 {self.audio_offset_ms}ms）"
               if self.has_audio else ""),
        ]
        return "\n".join(lines)


def _stream_start_ms(stream) -> int:
    """流的起点（相对容器，ms）。"""
    try:
        st = stream.start_time
        if st is None:
            return 0
        return int(round(float(st) * float(stream.time_base) * 1000))
    except Exception:  # noqa: BLE001
        return 0


def probe(path: str | Path) -> StreamInfo:
    """读流信息并建立统一时间轴（只读，不解码全部帧）。"""
    av = require_av()
    src = Path(str(path))
    if not src.is_file():
        raise FileNotFoundError(f"视频文件不存在: {src}")
    try:
        container = av.open(str(src), mode="r")
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"无法打开视频文件（格式不支持或文件损坏）: {src} ({exc})") from exc

    info = StreamInfo(path=str(src).replace("\\", "/"))
    try:
        try:
            if container.duration:
                info.duration_ms = int(container.duration / 1000)
        except Exception:  # noqa: BLE001
            pass

        video_streams = list(container.streams.video)
        if video_streams:
            v = video_streams[0]
            info.video_stream_index = v.index
            info.width = int(getattr(v, "width", 0) or 0)
            info.height = int(getattr(v, "height", 0) or 0)
            info.video_start_ms = _stream_start_ms(v)
            rate = getattr(v, "average_rate", None) or getattr(v, "guessed_rate", None)
            if rate:
                try:
                    info.fps = float(rate)
                except Exception:  # noqa: BLE001
                    info.fps = 0.0
            tb = v.time_base
            if tb is not None:
                info.meta["video_time_base"] = f"{tb.numerator}/{tb.denominator}"

        audio_streams = list(container.streams.audio)
        if audio_streams:
            a = audio_streams[0]
            info.has_audio = True
            info.audio_stream_index = a.index
            info.audio_start_ms = _stream_start_ms(a)
            info.audio_offset_ms = info.audio_start_ms - info.video_start_ms
            try:
                info.audio_rate = int(getattr(a, "sample_rate", 0) or 0)
            except Exception:  # noqa: BLE001
                info.audio_rate = 0
            try:
                layout = getattr(a, "layout", None)
                info.audio_channels = len(layout.channels) if layout is not None else 0
            except Exception:  # noqa: BLE001
                info.audio_channels = 0

        # 可变帧率探测：抽首 60 个视频包的 pts 间隔，波动 >15% 视为 VFR
        if video_streams and info.video_stream_index is not None:
            info.vfr = _detect_vfr(container, video_streams[0])
    finally:
        try:
            container.close()
        except Exception:  # noqa: BLE001
            pass
    return info


def _detect_vfr(container, stream) -> bool:
    """按前若干视频包 PTS 间隔判断是否可变帧率。"""
    try:
        pts_list = []
        tb = stream.time_base
        for i, packet in enumerate(container.demux(stream)):
            if i > 80 or len(pts_list) >= 40:
                break
            if packet.pts is None:
                continue
            pts_list.append(float(packet.pts) * float(tb))
        if len(pts_list) < 6:
            return False
        gaps = [b - a for a, b in zip(pts_list, pts_list[1:]) if b - a > 0.0001]
        if not gaps:
            return False
        avg = sum(gaps) / len(gaps)
        if avg <= 0:
            return False
        jitter = max(abs(g - avg) for g in gaps) / avg
        return jitter > 0.15
    except Exception:  # noqa: BLE001
        return False


def is_video_path(path: str) -> bool:
    """扩展名是否为视频（配置扩展名由调用方结合 config 判定，此处仅默认清单）。"""
    return str(path or "").lower().endswith(VIDEO_EXTENSIONS)


def is_audio_path(path: str) -> bool:
    return str(path or "").lower().endswith(AUDIO_EXTENSIONS)


def configured_video_extensions(cfg) -> tuple:
    """从 config.video.extensions 读取视频扩展名（缺省回退默认清单）。"""
    exts = getattr(cfg, "extensions", None) if cfg is not None else None
    out = []
    for e in exts or []:
        s = str(e).strip().lower()
        if s:
            out.append(s if s.startswith(".") else "." + s)
    return tuple(out) or VIDEO_EXTENSIONS


def configured_audio_extensions(cfg) -> tuple:
    exts = getattr(cfg, "audio_extensions", None) if cfg is not None else None
    out = []
    for e in exts or []:
        s = str(e).strip().lower()
        if s:
            out.append(s if s.startswith(".") else "." + s)
    return tuple(out) or AUDIO_EXTENSIONS
