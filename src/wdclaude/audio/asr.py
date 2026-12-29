"""腾讯混元 ASR 适配器（spec 5.2 / 9.2）。

硬约束（spec 9.2）：
- 代码中只按配置取模型标识，禁止出现硬编码的模型名
- 路由来自 model_key.yaml 的 asr 段：
    asr:
      provider: tencent_hunyuan     # 指向服务商节名
      model: hy_asr_3_0             # 模型标识
      endpoint: ""                  # 如使用默认端点可留空
  服务商节包含 api_key / base_url / model_name（与项目既有 provider 节同构）

识别调用：优先 HTTP 上传（multipart，OpenAI 风格 /audio/transcriptions 或
服务商约定的 asr 端点），失败或流式需求时可用 WebSocket；端点与路径可配置。

返回 TranscriptSegment（t0_ms/t1_ms 为全局时间锚点；分片边界锚点始终可用，
服务商返回句级/词级时间戳时叠加提高精度）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from wdclaude.audio.vad import Segment
from wdclaude.audio.wav import write_wav_slice

logger = logging.getLogger(__name__)


class AsrConfigError(RuntimeError):
    """asr 配置缺失或非法（启动前检查项，直接报错而非静默失效）。"""


@dataclass
class AsrRoute:
    """ASR 路由（全部来自配置）。"""

    provider: str
    model: str
    endpoint: str
    api_key: str
    base_url: str
    language: str = "zh"
    timeout: float = 60.0
    extra: dict = field(default_factory=dict)


@dataclass
class TranscriptSegment:
    """一句转写 + 全局时间锚点。"""

    t0_ms: int
    t1_ms: int
    text: str
    confidence: float | None = None

    def to_dict(self) -> dict:
        return {
            "t0_ms": self.t0_ms,
            "t1_ms": self.t1_ms,
            "text": self.text,
            "confidence": self.confidence,
        }


def resolve_asr_route(global_cfg) -> AsrRoute:
    """从配置解析 ASR 路由（model_key.yaml 的 asr 段 + 服务商节）。"""
    asr_cfg = getattr(global_cfg, "asr", None)
    if asr_cfg is None:
        raise AsrConfigError(
            "缺少 asr 配置段（model_key.yaml 的 asr 路由）。请按 spec/video_audio_spec.md 9.2 补充。"
        )
    provider = str(getattr(asr_cfg, "provider", "") or "").strip()
    model = str(getattr(asr_cfg, "model", "") or "").strip()
    endpoint = str(getattr(asr_cfg, "endpoint", "") or "").strip()
    if not provider or not model:
        raise AsrConfigError("asr 配置不完整：需要 provider 与 model（不得在代码中硬编码模型名）")
    section = getattr(global_cfg, provider, None)
    if section is None:
        raise AsrConfigError(f"asr.provider 指向的服务商节 {provider!r} 不存在")
    api_key = str(getattr(section, "api_key", "") or "")
    base_url = str(getattr(section, "base_url", "") or "")
    model_name = str(getattr(section, "model_name", "") or "")
    if not api_key or not base_url:
        raise AsrConfigError(
            f"服务商节 {provider!r} 缺少 api_key 或 base_url（模型名取 asr.model={model!r}）"
        )
    if endpoint == "":
        endpoint = base_url.rstrip("/") + "/audio/transcriptions"
    return AsrRoute(
        provider=provider,
        model=model or model_name,
        endpoint=endpoint,
        api_key=api_key,
        base_url=base_url,
        language=str(getattr(asr_cfg, "language", "zh") or "zh"),
        timeout=float(getattr(asr_cfg, "timeout", 60.0) or 60.0),
        extra={str(k): v for k, v in vars(asr_cfg).items() if k not in ("provider", "model", "endpoint")},
    )


def _cache_key(audio_bytes: bytes, route: AsrRoute, hotwords: list[str]) -> str:
    """结果缓存键：sha256(音频) + ASR 模型标识 + 热词版本（spec 5.4）。"""
    h = hashlib.sha256()
    h.update(audio_bytes)
    h.update(b"|")
    h.update(route.model.encode("utf-8"))
    h.update(b"|")
    h.update(";".join(hotwords).encode("utf-8"))
    return h.hexdigest()


def _cache_dir() -> Path:
    try:
        from wdclaude.paths import paths as _paths

        d = _paths.cache_dir / "asr"
    except Exception:  # noqa: BLE001
        d = Path(tempfile.gettempdir()) / "wdclaude_asr_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_cache(key: str) -> str | None:
    try:
        p = _cache_dir() / f"{key}.json"
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            return str(data.get("text") or "")
    except Exception:  # noqa: BLE001
        return None
    return None


def _write_cache(key: str, text: str) -> None:
    try:
        p = _cache_dir() / f"{key}.json"
        p.write_text(json.dumps({"text": text}, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _parse_response(raw_text: str) -> str:
    """解析服务端响应：优先提取 text；若返回分段结构则按行拼接。"""
    try:
        data = json.loads(raw_text)
    except Exception:  # noqa: BLE001
        return str(raw_text or "").strip()
    if isinstance(data, dict):
        for key in ("text", "transcript", "result", "content"):
            v = data.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        segs = data.get("segments") or data.get("sentences") or data.get("result")
        if isinstance(segs, list):
            parts = []
            for s in segs:
                if isinstance(s, dict):
                    tx = s.get("text") or s.get("transcript") or ""
                    if tx:
                        parts.append(str(tx))
                elif isinstance(s, str):
                    parts.append(s)
            if parts:
                return "".join(parts).strip()
    if isinstance(data, list):
        parts = []
        for s in data:
            if isinstance(s, dict) and s.get("text"):
                parts.append(str(s.get("text")))
        if parts:
            return "".join(parts).strip()
    return str(data).strip() if data else ""


def _call_once(slice_path: Path, route: AsrRoute, hotwords: list[str]) -> str:
    """对单个 WAV 分片调用 ASR（multipart 上传）。"""
    import httpx

    headers = {"Authorization": f"Bearer {route.api_key}"}
    data = {
        "model": route.model,
        "language": route.language,
    }
    if hotwords:
        data["hotwords"] = ",".join(hotwords)
    try:
        with open(slice_path, "rb") as fp:
            files = {"file": (slice_path.name, fp, "audio/wav")}
            with httpx.Client(timeout=route.timeout, trust_env=False) as client:
                resp = client.post(route.endpoint, headers=headers, data=data, files=files)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"ASR 请求失败（{route.endpoint}）: {exc}") from exc
    if resp.status_code >= 400:
        raise RuntimeError(
            f"ASR 服务返回错误 {resp.status_code}（{route.endpoint}）: {resp.text[:300]}"
        )
    return _parse_response(resp.text)


def transcribe_segments(
    wav_path: str | Path,
    segments: list[Segment],
    arr,
    rate: int,
    route: AsrRoute,
    *,
    hotwords: list[str] | None = None,
    on_progress=None,
    check_interrupt=None,
) -> list[TranscriptSegment]:
    """逐分片识别并合并为全局时间锚点的转写清单（spec 5.2 第 3-5 步）。"""
    import numpy as np

    hot = list(hotwords or [])
    out: list[TranscriptSegment] = []
    total = max(1, len(segments))
    work = _cache_dir() / f"slice_{hashlib.sha1(str(wav_path).encode()).hexdigest()[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    for i, seg in enumerate(segments):
        if check_interrupt is not None and check_interrupt():
            break
        chunk = arr[seg.start_sample:seg.end_sample]
        if len(chunk) == 0:
            continue
        slice_path = write_wav_slice(chunk, rate, work / f"seg_{seg.index:03d}.wav")
        audio_bytes = slice_path.read_bytes()
        key = _cache_key(audio_bytes, route, hot)
        cached = _read_cache(key)
        if cached is not None:
            text = cached
        else:
            text = _call_once(slice_path, route, hot)
            _write_cache(key, text)
        if text:
            out.append(
                TranscriptSegment(
                    t0_ms=seg.t0_ms,
                    t1_ms=seg.t1_ms,
                    text=text,
                    confidence=None,
                )
            )
        if on_progress is not None:
            try:
                on_progress((i + 1) / total)
            except Exception:  # noqa: BLE001
                pass
    return out


def transcribe_file(
    source: str | Path,
    global_cfg,
    *,
    hotwords: list[str] | None = None,
    on_progress=None,
    check_interrupt=None,
) -> tuple[list[TranscriptSegment], int]:
    """从视频/音频文件识别：抽 WAV → VAD 分片 → 混元 ASR → 时间锚点合并。

    Returns:
        (转写清单, 音频时长 ms)
    """
    from wdclaude.audio import extract_wav
    from wdclaude.audio.vad import split_segments
    from wdclaude.audio.wav import read_wav_mono

    route = resolve_asr_route(global_cfg)
    video_cfg = getattr(global_cfg, "video", None)
    merge_gap = int(getattr(video_cfg, "vad_merge_gap_ms", 1200) or 1200)
    max_seg = int(getattr(video_cfg, "max_segment_ms", 240000) or 240000)

    tmp_dir = _cache_dir() / "wav"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    wav_path = tmp_dir / f"{Path(str(source)).stem}.wav"
    _, duration_ms = extract_wav(source, wav_path, check_interrupt=check_interrupt)
    arr, rate = read_wav_mono(wav_path)
    segments = split_segments(arr, rate, merge_gap_ms=merge_gap, max_segment_ms=max_seg)
    transcript = transcribe_segments(
        wav_path, segments, arr, rate, route,
        hotwords=hotwords, on_progress=on_progress, check_interrupt=check_interrupt,
    )
    return transcript, duration_ms
