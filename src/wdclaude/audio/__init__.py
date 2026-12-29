"""音频输入模块（spec/video_audio_spec.md 第 5 章）。

- wav：从视频/音频抽 16kHz 单声道 WAV（PyAV 解码）
- vad：能量阈值 VAD 分片（静音 ≥1.2s 切分，单片 ≤240s）
- asr：腾讯混元 ASR 适配器（模型与端点全部来自配置，不硬编码）
- hotwords：从项目目录树/符号表生成临时热词
- cache：识别结果缓存（sha256 + 模型标识 + 热词版本）

时间锚点由「我们的 VAD 分片 + PTS 归一化」产生，不依赖厂商时间戳保证。
依赖惰性导入：av / numpy 缺失时抛 VideoDependencyError。
"""
from __future__ import annotations

from wdclaude.audio.wav import extract_wav, write_wav
from wdclaude.audio.vad import Segment, split_segments

__all__ = ["extract_wav", "write_wav", "Segment", "split_segments"]
