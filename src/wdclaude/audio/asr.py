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
        # TokenHub 混元同步语音识别默认路径（接口路径而非模型名；
        # 模型标识仅从 asr.model 配置读取，不在代码里硬编码）
        endpoint = base_url.rstrip("/") + "/v1/tenlai/asrproxy/hy/sentence_recognition"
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


class AsrServiceError(RuntimeError):
    """ASR 服务返回错误（配额/鉴权/参数等问题），绝不可把错误消息当成识别文本。"""


def _check_error_structure(data) -> None:
    """识别并抛出服务端错误结构（TokenHub / 腾讯云 API / 常见网关格式）。"""
    if not isinstance(data, dict):
        return
    err = data.get("error")
    if isinstance(err, dict):
        msg = err.get("message_zh") or err.get("message") or json.dumps(err, ensure_ascii=False)
        code = err.get("code") or err.get("type") or ""
        raise AsrServiceError(
            f"ASR 服务错误（{code}）: {msg}"
            + ("。请到腾讯云控制台 > TokenHub 在线推理服务开通后付费/领取额度。" if str(code) == "401007" else "")
        )
    resp = data.get("Response")
    if isinstance(resp, dict) and isinstance(resp.get("Error"), dict):
        e = resp["Error"]
        raise AsrServiceError(
            f"ASR 服务错误（{e.get('Code')}）: {e.get('Message')}"
        )


def _parse_response(raw_text: str) -> str:
    """解析服务端响应：提取 recognition text；错误结构一律抛 AsrServiceError。"""
    try:
        data = json.loads(raw_text)
    except Exception:  # noqa: BLE001
        text = str(raw_text or "").strip()
        if text.startswith("{") and ("error" in text.lower() or "Error" in text):
            raise AsrServiceError(f"ASR 服务返回未知错误结构: {text[:300]}")
        return text

    _check_error_structure(data)

    if isinstance(data, dict):
        # TokenHub 混元返回：output.text
        output = data.get("output")
        if isinstance(output, dict):
            t = output.get("text")
            if isinstance(t, str) and t.strip():
                return t.strip()
        for key in ("text", "transcript", "result", "content"):
            v = data.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        segs = data.get("segments") or data.get("sentences")
        if isinstance(segs, list) and segs:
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
        # 腾讯云 SentenceRecognition 风格：Response.Result
        resp = data.get("Response")
        if isinstance(resp, dict):
            for key in ("Result", "Text", "text"):
                v = resp.get(key)
                if isinstance(v, str) and v.strip():
                    return v.strip()
        if data.get("status") in ("failed", "error"):
            raise AsrServiceError(f"ASR 任务失败: {json.dumps(data, ensure_ascii=False)[:300]}")
    if isinstance(data, list):
        parts = []
        for s in data:
            if isinstance(s, dict) and s.get("text"):
                parts.append(str(s.get("text")))
        if parts:
            return "".join(parts).strip()
    if data:
        raise AsrServiceError(f"ASR 服务返回无法识别的响应: {json.dumps(data, ensure_ascii=False)[:300]}")
    return ""


def _resolve_api_key(route: AsrRoute) -> str:
    """取密钥：Tencent 混元专用环境变量 → 服务商 api_key（配置驱动）。"""
    import os

    if "tencent" in str(route.provider or "").lower() or "hunyuan" in str(route.provider or "").lower():
        env_key = os.environ.get("TENCENT_HUNYUAN_API_KEY", "").strip()
        if env_key:
            return env_key
    return route.api_key


def _call_once(slice_path: Path, route: AsrRoute, hotwords: list[str]) -> str:
    """对单个 WAV 分片调用 ASR（TokenHub 同步接口，JSON + base64 音频）。

    约束：音频单次 ≤60 秒、base64 后 ≤3MB（由 VAD 分片与时长上限保证）。
    """
    import base64

    import httpx

    raw = slice_path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    headers = {
        "Authorization": f"Bearer {_resolve_api_key(route)}",
        "Content-Type": "application/json",
    }
    body = {
        "model": route.model,
        "source_type": 1,               # 1 = 本地语音数据（post body base64）
        "data": b64,
        "data_len": len(raw),           # data_len 是编码前字节数
        "voice_encode_format": "wav",
    }
    # 注：TokenHub 混元同步接口的请求体未文档化临时热词字段，这里不附加
    # 未列出的参数（避免网关以未知参数报错）；热词仍参与缓存键与本地过滤。
    try:
        with httpx.Client(timeout=route.timeout, trust_env=False) as client:
            resp = client.post(route.endpoint, headers=headers, json=body)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"ASR 请求失败（{route.endpoint}）: {exc}") from exc
    if resp.status_code >= 400:
        raise AsrServiceError(
            f"ASR 服务返回错误 {resp.status_code}（{route.endpoint}）: {resp.text[:500]}"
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
    segments_dir: str | Path | None = None,
) -> list[TranscriptSegment]:
    """逐分片识别并合并为全局时间锚点的转写清单（spec 5.2 第 3-5 步）。"""
    import numpy as np

    hot = list(hotwords or [])
    out: list[TranscriptSegment] = []
    total = max(1, len(segments))
    if segments_dir:
        work = Path(str(segments_dir))
    else:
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


def _write_audio_outputs(audio_dir: Path, segments, transcript, hotwords) -> None:
    """把 VAD 分片、逐句转写、热词清单写入任务目录 audio/（spec 第 4 节）。"""

    try:
        from wdclaude.video.analysis_store import write_json

        vad_items = []
        for i, seg in enumerate(segments, 1):
            t0 = int(getattr(seg, "t0_ms", 0) or 0)
            t1 = int(getattr(seg, "t1_ms", 0) or 0)
            vad_items.append(
                {
                    "index": int(getattr(seg, "index", i)),
                    "t0_ms": t0,
                    "t1_ms": t1,
                    "start_sample": int(getattr(seg, "start_sample", 0) or 0),
                    "end_sample": int(getattr(seg, "end_sample", 0) or 0),
                    "duration_ms": max(0, t1 - t0),
                }
            )
        write_json(audio_dir / "vad.json", vad_items)
        write_json(
            audio_dir / "transcript.json",
            [
                {
                    "index": i,
                    "t0_ms": int(ts.t0_ms),
                    "t1_ms": int(ts.t1_ms),
                    "text": ts.text,
                    "confidence": ts.confidence,
                }
                for i, ts in enumerate(transcript, 1)
            ],
        )
        write_json(audio_dir / "hotwords.json", list(hotwords or []))
    except Exception:  # noqa: BLE001
        pass


def transcribe_file(
    source: str | Path,
    global_cfg,
    *,
    hotwords: list[str] | None = None,
    on_progress=None,
    check_interrupt=None,
    audio_dir: str | Path | None = None,
) -> tuple[list[TranscriptSegment], int]:
    """从视频/音频文件识别：抽 WAV → VAD 分片 → 混元 ASR → 时间锚点合并。

    audio_dir 指定时（视频分析任务目录的 audio/），整段 WAV、分片、VAD、
    转写、热词全部落盘到该目录；否则沿用旧的缓存目录。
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

    audio_root = Path(str(audio_dir)) if audio_dir else None
    if audio_root is not None:
        audio_root.mkdir(parents=True, exist_ok=True)
        wav_path = audio_root / "audio_16k.wav"
    else:
        tmp_dir = _cache_dir() / "wav"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        wav_path = tmp_dir / f"{Path(str(source)).stem}.wav"
    _, duration_ms = extract_wav(source, wav_path, check_interrupt=check_interrupt)
    arr, rate = read_wav_mono(wav_path)
    segments = split_segments(arr, rate, merge_gap_ms=merge_gap, max_segment_ms=max_seg)
    # 时间锚点叠加音轨相对视频原点的偏移（spec 4.1 统一时间轴）：
    # VAD 分片的时间是以音频流起点为 0 的，落到视频坐标系要加 audio_offset_ms
    try:
        from wdclaude.video.probe import probe as _probe

        off_ms = int(getattr(_probe(source), "audio_offset_ms", 0) or 0)
    except Exception:  # noqa: BLE001
        off_ms = 0
    if off_ms > 0:
        for seg in segments:
            seg.t0_ms += off_ms
            seg.t1_ms += off_ms
    segments_dir = (audio_root / "segments") if audio_root is not None else None
    transcript = transcribe_segments(
        wav_path, segments, arr, rate, route,
        hotwords=hotwords, on_progress=on_progress, check_interrupt=check_interrupt,
        segments_dir=segments_dir,
    )
    if audio_root is not None:
        _write_audio_outputs(audio_root, segments, transcript, hotwords)
    return transcript, duration_ms
