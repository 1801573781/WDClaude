"""视频输入模块（spec/video_audio_spec.md）。

- probe：PyAV 读流信息与时间轴归一化（第 4 章）
- frames：去重关键帧 + 帧差变化事件（第 6 章）
- pipeline：证据对装配与 native parts 构造（第 7、8 章）

依赖（av / numpy）一律惰性导入：纯文本会话零激活；缺依赖时抛
VideoDependencyError（明确报错，不静默失败）。
"""
from __future__ import annotations

from wdclaude.video.probe import StreamInfo, VideoDependencyError, probe, require_av

__all__ = ["StreamInfo", "VideoDependencyError", "probe", "require_av"]
