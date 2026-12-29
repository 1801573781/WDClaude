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
    """重采样到 16k 并混成单声道（线性插值足够用于 ASR 分片）。

    注意 PyAV AudioFrame.to_ndarray() 的形状是 (channels, samples)，
    不是 (samples, channels)：混声道必须沿 axis=0 取均值。此前误用
    mean(axis=1) 会把整段音频压成 1 个采样点，导致 WAV 时长为 0、
    VAD 切不出任何分片、ASR 得到 0 句语音。
    """
    arr = np.asarray(samples, dtype="float32")
    if arr.ndim == 2:
        if arr.shape[0] <= 8:
            arr = arr.mean(axis=0)
        elif arr.shape[1] <= 8:
            arr = arr.mean(axis=1)
        else:
            arr = arr.reshape(-1)
    else:
        arr = arr.reshape(-1)
    arr = arr.astype("float32")
    if arr.size < 2 or src_rate == SAMPLE_RATE or src_rate <= 0:
        return arr
    ratio = SAMPLE_RATE / float(src_rate)
    n_out = max(1, int(len(arr) * ratio))
    idx = np.linspace(0, len(arr) - 1, n_out)
    return np.interp(idx, np.arange(len(arr)), arr).astype("float32")


def extract_wav(source: str | Path, out_wav: str | Path, *, check_interrupt=None) -> tuple[Path, int]:
    """把视频/音频文件的音轨解码为 16k 单声道 WAV。

    用 PyAV AudioResampler 直接输出 16kHz 单声道 float32（format="flt"）；
    若重采样器不可用，回退为原始帧手工混音 + 线性重采样。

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
    chunks: list = []
    src_rate = SAMPLE_RATE
    direct = False

    def _collect(frames) -> None:
        if frames is None:
            return
        if not isinstance(frames, (list, tuple)):
            frames = [frames]
        for f in frames:
            try:
                a = np.asarray(f.to_ndarray())
            except Exception:  # noqa: BLE001
                continue
            if a.dtype.kind in ("i", "u"):
                a = a.astype("float32") / 32768.0
            else:
                a = a.astype("float32")
            if a.ndim == 2:
                if a.shape[0] <= 8:
                    a = a.mean(axis=0)
                elif a.shape[1] <= 8:
                    a = a.mean(axis=1)
            a = a.reshape(-1)
            if a.size:
                chunks.append(a)

    try:
        streams = list(container.streams.audio)
        if not streams:
            raise RuntimeError(f"文件没有音轨: {src}")
        astream = streams[0]
        src_rate = int(getattr(astream, "sample_rate", 0) or SAMPLE_RATE)
        resampler = None
        try:
            resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
            direct = True
        except Exception:  # noqa: BLE001
            resampler = None
        for frame in container.decode(astream):
            if check_interrupt is not None and check_interrupt():
                break
            if resampler is not None:
                try:
                    _collect(resampler.resample(frame))
                    continue
                except Exception:  # noqa: BLE001
                    direct = False
            _collect([frame])
        if resampler is not None:
            try:
                _collect(resampler.resample(None))
            except Exception:  # noqa: BLE001
                pass
    finally:
        try:
            container.close()
        except Exception:  # noqa: BLE001
            pass

    if not chunks:
        raise RuntimeError(f"音轨解码为空: {src}")
    mono = np.concatenate([c.reshape(-1) for c in chunks]).astype("float32")
    if not direct:
        mono = _to_mono_16k(mono, src_rate, np)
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
