"""音轨抽取：从视频/音频文件解码出 16kHz / 16bit / 单声道 WAV（spec 5.2）。

用 PyAV 解码音轨（不依赖外部 ffmpeg 二进制）。
"""
from __future__ import annotations

import wave
from pathlib import Path
from typing import List

from wdclaude.video.probe import VideoDependencyError, require_av, require_numpy

SAMPLE_RATE = 16000


def _to_mono_16k(samples, src_rate: int, np):
    """重采样到 16k 并混成单声道（线性插值足够用于 ASR 分片）。"""
    arr = samples.reshape(-1) if samples.ndim == 1 else samples.mean(axis=1)
    arr = arr.astype("float32")
    if src_rate == SAMPLE_RATE or src_rate <= 0:
        return arr
    ratio = SAMPLE_RATE / float(src_rate)
    n_out = max(1, int(len(arr) * ratio))
    idx = np.linspace(0, len(arr) - 1, n_out)
    return np.interp(idx, np.arange(len(arr)), arr).astype("float32")


def extract_wav(source: str | Path, out_wav: str | Path, *, check_interrupt=None) -> tuple[Path, int]:
    """把视频/音频文件的音轨解码为 16k 单声道 WAV。

    Returns:
        (wav 路径, 音频时长毫秒)
    """
    av = require_av()
    np = require_numpy()
    src = Path(str(source))
    out = Path(str(out_wav))
    if not src.is_file():
        raise FileNotFoundError(f"源文件不存在: {src}")

    container = av.open(str(src), mode="r")
    chunks = []
    src_rate = SAMPLE_RATE
    try:
        streams = list(container.streams.audio)
        if not streams:
            raise RuntimeError(f"文件没有音轨: {src}")
        astream = streams[0]
        src_rate = int(getattr(astream, "sample_rate", 0) or SAMPLE_RATE)
        try:
            resampler = av.AudioResampler(format="flt", layout="mono", rate=src_rate)
        except Exception:  # noqa: BLE001
            resampler = None
        for frame in container.decode(astream):
            if check_interrupt is not None and check_interrupt():
                break
            frames = [frame]
            if resampler is not None:
                try:
                    frames = resampler.resample(frame)
                except Exception:  # noqa: BLE001
                    frames = [frame]
            for f in frames or [frame]:
                try:
                    arr = f.to_ndarray()
                except Exception:  # noqa: BLE001
                    continue
                chunks.append(arr.astype("float32"))
    finally:
        try:
            container.close()
        except Exception:  # noqa: BLE001
            pass

    if not chunks:
        raise RuntimeError(f"音轨解码为空: {src}")
    data = np.concatenate(chunks, axis=1) if chunks[0].ndim == 2 else np.concatenate(chunks)
    mono = _to_mono_16k(data, src_rate, np)
    write_wav(mono, out)
    return out, int(len(mono) / SAMPLE_RATE * 1000)


def write_wav(mono_f32, out_wav: str | Path) -> Path:
    """把 float32 单声道样本写为 16bit PCM WAV。"""
    np = require_numpy()
    out = Path(str(out_wav))
    out.parent.mkdir(parents=True, exist_ok=True)
    arr = np.clip(np.asarray(mono_f32, dtype="float32"), -1.0, 1.0)
    pcm = (arr * 32767.0).astype("<i2")
    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())
    return out


def read_wav_mono(path: str | Path):
    """读取 WAV 为 float32 单声道数组（供 VAD 分片使用）。"""
    np = require_numpy()
    with wave.open(str(path), "rb") as wf:
        nch = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if width != 2:
        raise VideoDependencyError(f"仅支持 16bit WAV: {path}")
    arr = np.frombuffer(raw, dtype="<i2").astype("float32") / 32767.0
    if nch > 1:
        arr = arr.reshape(-1, nch).mean(axis=1)
    return arr, rate


def write_wav_slice(arr, rate: int, out_wav: str | Path) -> Path:
    """把 float32 片段写成独立 WAV（用于 ASR 分片上传）。"""
    np = require_numpy()
    out = Path(str(out_wav))
    out.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(np.asarray(arr, dtype="float32"), -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(rate))
        wf.writeframes(pcm.tobytes())
    return out
