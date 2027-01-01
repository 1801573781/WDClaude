"""视频证据管线（spec/video_audio_spec.md 第 4~8 章）。

五层：
1. 统一时间轴（probe）
2. 音轨 → VAD 分片 → 混元 ASR → 逐句转写 + 分片锚点（audio）
3. 画面 → 去重关键帧 + 变化事件 bbox（frames）
4. 证据对装配：每句转写配 [t0-1.5s, t1+1.5s] 窗口内帧与变化事件
5. 产出 native B 消息（文本清单 + 若干 image_url 块）

约束：
- 帧图只能放在 user / tool 消息中（主模型能力边界）
- 进度通过 on_progress(stage, pct) 回调；每个阶段检查 check_interrupt
- 原视频/抽帧/ WAV 落盘在 B/.wdclaude/media/video/<stem>_<hash>/ 下，按
  max_store_mb 配额清理最旧目录
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from wdclaude.video.probe import (
    StreamInfo,
    fmt_ts,
    probe,
    require_av,
    configured_video_extensions,
    configured_audio_extensions,
)

logger = logging.getLogger(__name__)


def _cfg(obj, key: str, default=None):
    """从 SimpleNamespace / dict 读取配置项。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


@dataclass
class EvidenceFrame:
    id: str
    t_ms: int
    path: str
    width: int = 0
    height: int = 0

    def to_dict(self) -> dict:
        return {"id": self.id, "t_ms": self.t_ms, "t": fmt_ts(self.t_ms), "path": self.path}


@dataclass
class EvidenceEvent:
    t_ms: int
    bbox: tuple
    before: str
    after: str
    crop: str = ""
    area: int = 0

    def to_dict(self) -> dict:
        return {
            "t_ms": self.t_ms,
            "t": fmt_ts(self.t_ms),
            "bbox": list(self.bbox),
            "area": self.area,
            "before": self.before,
            "after": self.after,
            "crop": self.crop,
        }


@dataclass
class UtteranceEvidence:
    """一条语音的证据包（spec 第 7 章）。"""

    index: int
    text: str
    t0_ms: int
    t1_ms: int
    frames: list[EvidenceFrame] = field(default_factory=list)
    events: list[EvidenceEvent] = field(default_factory=list)
    low_confidence: bool = False

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "text": self.text,
            "t0_ms": self.t0_ms,
            "t1_ms": self.t1_ms,
            "t0": fmt_ts(self.t0_ms),
            "t1": fmt_ts(self.t1_ms),
            "frames": [f.to_dict() for f in self.frames],
            "events": [e.to_dict() for e in self.events],
            "low_confidence": self.low_confidence,
        }


@dataclass
class VideoEvidence:
    """一次视频处理的完整证据包结果。"""

    source: str
    stream: StreamInfo
    utterances: list[UtteranceEvidence] = field(default_factory=list)
    frames: list[EvidenceFrame] = field(default_factory=list)
    events: list[EvidenceEvent] = field(default_factory=list)
    work_dir: str = ""
    media_kind: str = "video"
    has_audio: bool = False
    asr_error: str = ""
    duration_ms: int = 0
    summary: str = ""

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "duration_ms": self.duration_ms,
            "media_kind": self.media_kind,
            "has_audio": self.has_audio,
            "work_dir": self.work_dir,
            "frames": [f.to_dict() for f in self.frames],
            "events": [e.to_dict() for e in self.events],
            "utterances": [u.to_dict() for u in self.utterances],
            "summary": self.summary,
        }


def video_media_root() -> Path:
    """视频媒体落盘根：B/.wdclaude/media/video。"""
    try:
        from wdclaude.paths import paths as _paths

        root = _paths.media_root / "video"
    except Exception:  # noqa: BLE001
        root = Path.cwd() / ".wdclaude" / "media" / "video"
    root.mkdir(parents=True, exist_ok=True)
    return root


def work_dir_for(video_path: str | Path) -> Path:
    """为某视频分配稳定的工作目录：<media>/video/<stem>_<hash8>/frames。"""
    src = Path(str(video_path))
    try:
        digest = hashlib.sha1(src.read_bytes()[:65536]).hexdigest()[:8]
    except OSError:
        digest = hashlib.sha1(str(src).encode("utf-8")).hexdigest()[:8]
    base = video_media_root() / f"{src.stem}_{digest}"
    (base / "frames").mkdir(parents=True, exist_ok=True)
    return base


def enforce_quota(max_store_mb: int = 2048, keep_dirs: set[str] | None = None) -> int:
    """按配额清理最旧视频工作目录（spec 11 实施注意：原视频默认保留会占盘）。"""
    try:
        limit_bytes = max(32, int(max_store_mb)) * 1024 * 1024
        root = video_media_root()
        entries = []
        total = 0
        for child in root.iterdir():
            if not child.is_dir():
                continue
            size = 0
            try:
                for f in child.rglob("*"):
                    if f.is_file():
                        try:
                            size += f.stat().st_size
                        except OSError:
                            pass
            except OSError:
                pass
            total += size
            entries.append((child, size, child.stat().st_mtime if child.exists() else 0))
        if total <= limit_bytes:
            return 0
        entries.sort(key=lambda t: t[2])
        freed = 0
        for child, size, _ in entries:
            if total - freed <= limit_bytes:
                break
            if keep_dirs and str(child) in keep_dirs:
                continue
            try:
                shutil.rmtree(child, ignore_errors=True)
                freed += size
            except Exception:  # noqa: BLE001
                pass
        return freed
    except Exception:  # noqa: BLE001
        return 0


def _pick_frames_in_window(all_frames: list[EvidenceFrame], t0: int, t1: int, min_frames: int = 3) -> list[EvidenceFrame]:
    """在窗口 [t0, t1] 内取前/中/后至少 min_frames 帧；不足时补最近帧。"""
    inside = [f for f in all_frames if t0 <= f.t_ms <= t1]
    picked: list[EvidenceFrame] = []
    if inside:
        # 前/中/后
        mid = (t0 + t1) / 2
        first = inside[0]
        last = inside[-1]
        center = min(inside, key=lambda f: abs(f.t_ms - mid))
        for f in (first, center, last):
            if all(p.id != f.id for p in picked):
                picked.append(f)
        # 不足 min_frames：窗口内补
        for f in inside:
            if len(picked) >= min_frames:
                break
            if all(p.id != f.id for p in picked):
                picked.append(f)
    if len(picked) < min_frames and all_frames:
        # 窗口外补最近的
        mid = (t0 + t1) / 2
        nearest = sorted(all_frames, key=lambda f: abs(f.t_ms - mid))
        for f in nearest:
            if len(picked) >= min_frames:
                break
            if all(p.id != f.id for p in picked):
                picked.append(f)
    picked.sort(key=lambda f: f.t_ms)
    return picked[:max(min_frames, 3)]


def _finalize_task_dir(task_dir: Path, ev: VideoEvidence, global_cfg, conversation_id: str) -> None:
    """把 evidence 写成任务目录下的全部中间文件（spec/video_analysis_spec.md 第 4 节）。"""

    from wdclaude.video.analysis_store import analysis_cfg, write_json, write_meta, write_text_file

    cfg = analysis_cfg(global_cfg)
    info = ev.stream
    frames_list = [{"id": f.id, "t_ms": f.t_ms, "file": Path(f.path).name} for f in ev.frames]
    events_list = [
        {
            "t_ms": e.t_ms,
            "bbox": list(e.bbox),
            "area": e.area,
            "before": Path(e.before).name if e.before else "",
            "after": Path(e.after).name if e.after else "",
            "crop": Path(e.crop).name if e.crop else "",
        }
        for e in ev.events
    ]
    write_json(task_dir / "events.json", events_list)
    timeline = {
        "origin": "video_first_frame_pts = 0ms",
        "media_kind": ev.media_kind,
        "duration_ms": info.duration_ms,
        "width": info.width,
        "height": info.height,
        "fps": info.fps,
        "vfr": info.vfr,
        "has_audio": info.has_audio,
        "video_start_ms": info.video_start_ms,
        "audio_start_ms": info.audio_start_ms,
        "audio_offset_ms": info.audio_offset_ms,
        "frames": frames_list,
        "events": events_list,
        "utterances": [
            {
                "index": u.index,
                "text": u.text,
                "t0_ms": u.t0_ms,
                "t1_ms": u.t1_ms,
                "low_confidence": u.low_confidence,
                "frames": [f.id for f in u.frames],
                "events": [{"t_ms": e.t_ms, "bbox": list(e.bbox)} for e in u.events],
            }
            for u in ev.utterances
        ],
    }
    write_json(task_dir / "timeline.json", timeline)
    save_evidence(ev)
    if cfg.get("write_readable", True):
        try:
            write_text_file(task_dir / "evidence.md", _evidence_text_listing(ev))
        except Exception:  # noqa: BLE001
            pass
    status = "partial" if ev.asr_error else "ok"
    write_meta(
        task_dir,
        {
            "task": task_dir.name,
            "conversation_id": conversation_id,
            "status": status,
            "media_kind": ev.media_kind,
            "asr_error": ev.asr_error or "",
            "has_audio": bool(ev.has_audio),
            "duration_ms": int(ev.duration_ms or info.duration_ms or 0),
            "summary": ev.summary,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "counts": {
                "utterances": len(ev.utterances),
                "frames": len(ev.frames),
                "events": len(ev.events),
            },
        },
    )


def build_evidence(
    video_path: str | Path,
    global_cfg=None,
    *,
    conversation_id: str = "",
    session_title: str = "",
    on_progress=None,
    check_interrupt=None,
) -> VideoEvidence:
    """跑完整五层管线（除注入），返回 VideoEvidence。

    conversation_id 用于在 <工作区>/video_analysis/<会话>/<任务>/ 下落盘中间文件
    （spec/video_analysis_spec.md）；为空时按 cli_default 处理。
    on_progress(stage: str, pct: float) / check_interrupt() -> bool
    """
    from wdclaude.video.frames import _dhash  # noqa: F401  (惰性确认 frames 模块可用)

    cfg = _cfg(global_cfg, "video")
    src = Path(str(video_path))
    if not src.is_file():
        raise FileNotFoundError(f"视频文件不存在: {src}")

    def _progress(stage: str, pct: float) -> None:
        if on_progress is None:
            return
        try:
            on_progress(stage, float(pct))
        except Exception:  # noqa: BLE001
            pass

    def _interrupted() -> bool:
        return bool(check_interrupt and check_interrupt())

    _progress("读取视频信息", 0.02)
    info = probe(src)
    has_video = info.video_stream_index is not None and info.width > 0 and info.height > 0
    media_kind = "video" if has_video else "audio"

    conversation = str(conversation_id or "").strip() or "cli_default"
    task_dir = None
    write_meta = None
    write_json = None
    try:
        from wdclaude.video.analysis_store import (
            analysis_cfg,
            cleanup_quota,
            create_task_dir,
            unmark_active,
            write_json as _write_json,
            write_meta as _write_meta,
        )

        write_json = _write_json
        write_meta = _write_meta
        if bool(analysis_cfg(global_cfg).get("enabled", True)):
            task_dir = create_task_dir(
                conversation, src, session_title=session_title, global_cfg=global_cfg
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"创建视频分析任务目录失败，回退旧目录: {exc}")
        task_dir = None

    work = task_dir if task_dir is not None else work_dir_for(src)
    frames_dir = work / "frames"
    ev = VideoEvidence(
        source=str(src).replace("\\", "/"),
        stream=info,
        work_dir=str(work).replace("\\", "/"),
        media_kind=media_kind,
        has_audio=info.has_audio,
        duration_ms=info.duration_ms,
    )
    try:
        _stat = src.stat()
        _source_meta = {
            "path": str(src).replace("\\", "/"),
            "name": src.name,
            "size": int(_stat.st_size),
            "mtime": int(_stat.st_mtime),
        }
    except OSError:
        _source_meta = {"path": str(src).replace("\\", "/"), "name": src.name, "size": 0, "mtime": 0}
    if task_dir is not None and write_meta is not None:
        write_meta(
            task_dir,
            {
                "task": task_dir.name,
                "conversation_id": conversation,
                "session_title": session_title or "",
                "video": src.name,
                "source": _source_meta,
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "status": "running",
            },
        )

    # ---------- 第三层：画面（先抽帧，后面与语音配对） ----------
    scan = None
    if has_video:
        frames_cfg = _cfg(cfg, "frames")
        _progress("分析画面变化", 0.1)
        try:
            from wdclaude.video.frames import scan_frames

            scan = scan_frames(
                src,
                frames_dir,
                dedup_threshold=float(_cfg(frames_cfg, "dedup_threshold", 0.98) or 0.98),
                scene_threshold=float(_cfg(frames_cfg, "scene_threshold", 0.35) or 0.35),
                change_bbox_min_area=int(_cfg(frames_cfg, "change_bbox_min_area", 400) or 400),
                max_frames=int(_cfg(cfg, "max_scan_frames", 160) or 160),
                max_static_interval_ms=int(_cfg(cfg, "max_static_interval_ms", 2000) or 2000),
                frame_width=int(_cfg(_cfg(cfg, "inject"), "frame_width", 1280) or 1280),
                frame_height=int(_cfg(_cfg(cfg, "inject"), "frame_height", 720) or 720),
                jpeg_quality=int(_cfg(_cfg(cfg, "inject"), "jpeg_quality", 80) or 80),
                on_progress=lambda p: _progress("分析画面变化", 0.1 + 0.3 * float(p)),
                check_interrupt=_interrupted,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"抽帧失败: {exc}")
            scan = None
    else:
        _progress("准备音频", 0.1)

    if scan is not None:
        ev.frames = [EvidenceFrame(id=f.id, t_ms=f.t_ms, path=f.path, width=f.width, height=f.height) for f in scan.frames]
        ev.events = [
            EvidenceEvent(t_ms=e.t_ms, bbox=e.bbox, before=e.before_path, after=e.after_path,
                          crop=e.crop_path, area=e.area)
            for e in scan.events
        ]

    # ---------- 第二层：音轨 → ASR ----------
    segment_texts: list[tuple[int, int, str]] = []
    if info.has_audio:
        _progress("识别语音内容", 0.45)
        try:
            from wdclaude.audio.asr import transcribe_file

            hotwords_cfg = _cfg(cfg, "hotwords")
            hotwords = None
            if _cfg(hotwords_cfg, "enabled", True):
                try:
                    from wdclaude.audio.hotwords import build_hotwords
                    from wdclaude.paths import paths as _paths

                    root = _paths.b_project_root if hasattr(_paths, "b_project_root") else _paths.b_root
                    hotwords = build_hotwords(root, max_count=int(_cfg(hotwords_cfg, "max_count", 128) or 128))
                except Exception:  # noqa: BLE001
                    hotwords = None

            transcript, audio_ms = transcribe_file(
                src,
                global_cfg,
                hotwords=hotwords,
                on_progress=lambda p: _progress("识别语音内容", 0.45 + 0.35 * float(p)),
                check_interrupt=_interrupted,
                audio_dir=(work / "audio") if task_dir is not None else None,
            )
            for ts in transcript:
                segment_texts.append((ts.t0_ms, ts.t1_ms, ts.text))
        except Exception as exc:  # noqa: BLE001
            ev.asr_error = str(exc)
            logger.warning(f"语音识别失败（保留画面证据）: {exc}")
    else:
        _progress("无音轨，跳过语音", 0.5)
    if task_dir is not None and write_json is not None and not (info.has_audio and ev.asr_error == ""):
        # 无音轨（或 ASR 失败）：仍写空的分句/转写清单，方便「视频分析」页签完整展示
        try:
            audio_out = work / "audio"
            audio_out.mkdir(parents=True, exist_ok=True)
            if not (audio_out / "vad.json").exists():
                write_json(audio_out / "vad.json", [])
            if not (audio_out / "transcript.json").exists():
                write_json(audio_out / "transcript.json", [])
            if not (audio_out / "hotwords.json").exists():
                write_json(audio_out / "hotwords.json", [])
        except Exception:  # noqa: BLE001
            pass

    # ---------- 第四层：证据对装配 ----------
    _progress("整理画面证据", 0.85)
    evidence_cfg = _cfg(cfg, "evidence")
    before_ms = int(_cfg(evidence_cfg, "window_before_ms", 1500) or 1500)
    after_ms = int(_cfg(evidence_cfg, "window_after_ms", 1500) or 1500)
    min_frames = int(_cfg(evidence_cfg, "min_frames", 3) or 3)

    utterances: list[UtteranceEvidence] = []
    for idx, (t0, t1, text) in enumerate(segment_texts, 1):
        win0 = max(0, t0 - before_ms)
        win1 = t1 + after_ms
        frames = _pick_frames_in_window(ev.frames, win0, win1, min_frames)
        events = [e for e in ev.events if win0 <= e.t_ms <= win1]
        low_conf = bool(has_video) and len(frames) == 0 and len(events) == 0
        utterances.append(
            UtteranceEvidence(
                index=idx, text=text, t0_ms=t0, t1_ms=t1,
                frames=frames, events=events, low_confidence=low_conf,
            )
        )
    ev.utterances = utterances

    # 无音轨或 ASR 失败时，也给出整段画面概要（不阻断）
    # 空 stage 表示「进度阶段结束」，前端回到耗时显示
    _progress("", 1.0)
    ev.summary = _evidence_summary(ev)
    if task_dir is not None:
        try:
            _finalize_task_dir(task_dir, ev, global_cfg, conversation)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"写入视频分析中间文件失败: {exc}")
        finally:
            try:
                unmark_active(task_dir)
            except Exception:  # noqa: BLE001
                pass
            try:
                cleanup_quota(global_cfg)
            except Exception:  # noqa: BLE001
                pass
    else:
        try:
            enforce_quota(int(_cfg(cfg, "max_store_mb", 2048) or 2048), keep_dirs={str(work)})
        except Exception:  # noqa: BLE001
            pass
    return ev


def _evidence_summary(ev: VideoEvidence) -> str:
    if ev.media_kind == "audio":
        parts = [f"{len(ev.utterances)} 句语音", "纯音频输入"]
    else:
        parts = [f"{len(ev.utterances)} 句语音", f"{len(ev.frames)} 个关键帧", f"{len(ev.events)} 个变化事件"]
    if ev.asr_error:
        parts.append(f"ASR 失败（{ev.asr_error[:60]}）")
    if not ev.has_audio:
        parts.append("无音轨")
    return "，".join(parts)


def _fmt_bbox(bbox) -> str:
    try:
        return f"{int(bbox[0])},{int(bbox[1])},{int(bbox[2])},{int(bbox[3])}"
    except Exception:  # noqa: BLE001
        return ""


def _evidence_text_listing(ev: VideoEvidence, *, max_items: int = 40) -> str:
    """构造给主模型的证据清单文本（逐句转写 + 帧号 + 事件摘要 + 锚点）。"""
    packet_title = "音频证据包" if ev.media_kind == "audio" else "视频证据包"
    lines = [
        f"[{packet_title}] {ev.source}",
        ev.stream.to_text(),
        f"[证据概要] {ev.summary}",
    ]
    if ev.media_kind == "audio":
        lines.append("[说明] 纯音频输入，无画面证据；请按逐句转写理解语音内容。")
    if ev.asr_error:
        lines.append(f"[ASR 失败] {ev.asr_error[:300]}；以下仅画面证据与用户文字可用。")
    if not ev.has_audio:
        lines.append("[说明] 该文件无音轨，没有语音转写；请结合用户文字与画面帧理解需求。")

    lines.append("")
    lines.append("## 逐句转写与证据（时间锚点来自本系统的分片与 PTS 归一化）")
    if not ev.utterances:
        lines.append("（无语音转写结果）")
    for u in ev.utterances[:max_items]:
        fr = ", ".join(f"{f.id}@{fmt_ts(f.t_ms)}" for f in u.frames) or "无"
        ev_desc = ", ".join(f"t={fmt_ts(e.t_ms)} bbox=({_fmt_bbox(e.bbox)})" for e in u.events) or "无"
        flag = " [低置信度：窗口内无帧也无变化事件，必须回显确认]" if u.low_confidence else ""
        lines.append(
            f"{u.index}. [{fmt_ts(u.t0_ms)} - {fmt_ts(u.t1_ms)}] 「{u.text}」{flag}\n"
            f"   - 画面帧: {fr}\n"
            f"   - 变化事件: {ev_desc}"
        )
    if len(ev.utterances) > max_items:
        lines.append(f"…（共 {len(ev.utterances)} 句，已截断显示前 {max_items} 句）")

    if ev.events:
        lines.append("")
        lines.append("## 变化事件（屏幕录制里的点击/切换等时刻，bbox 为变化区域）")
        for i, e in enumerate(ev.events[:max_items], 1):
            crop = f"，特写 {Path(e.crop).name}" if e.crop else ""
            lines.append(f"E{i}. t={fmt_ts(e.t_ms)} bbox=({_fmt_bbox(e.bbox)}){crop}")

    lines.append("")
    lines.append("## 使用约束")
    lines.append("- 引用证据必须写时间锚点（例：语音 00:12.3；画面帧 F2；变化事件 t=00:12.9）")
    lines.append("- 指代不明（这个/它/那个）时必须先调用 video_grab 复查对应时刻的帧，禁止凭猜测")
    lines.append("- 有副作用的动作（删除、批量替换、执行命令）与低置信度句必须先回显确认")
    return "\n".join(lines)


def _image_part_for_frame(path: str, detail: str = "high") -> dict | None:
    """把帧图转成 OpenAI 兼容 image_url 块（base64 data URL）。"""
    p = Path(str(path))
    if not p.is_file():
        return None
    try:
        data = base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError:
        return None
    mime = "image/jpeg" if p.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime};base64,{data}", "detail": detail or "auto"},
    }


def select_injection_frames(ev: VideoEvidence, max_frames: int) -> list[tuple[str, str]]:
    """选出本轮注入的帧（按预算上限，优先每句证据帧 + 变化事件帧），返回 [(id, path)]。"""
    chosen: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(fid: str, path: str) -> None:
        if len(chosen) >= max_frames:
            return
        key = str(path).replace("\\", "/").lower()
        if not key or key in seen:
            return
        seen.add(key)
        chosen.append((fid, str(path).replace("\\", "/")))

    for u in ev.utterances:
        for f in u.frames:
            _add(f.id, f.path)
    for e in ev.events:
        if e.crop:
            _add(f"{Path(e.crop).stem}", e.crop)
    if not ev.utterances:
        for f in ev.frames:
            _add(f.id, f.path)
    return chosen


def build_native_b_message(
    ev: VideoEvidence,
    *,
    max_frames_per_turn: int = 16,
    detail: str = "high",
) -> tuple[dict | None, str]:
    """构造 native B 消息（文本清单 + image_url 块），并返回 (msg, summary)。

    结构与现有 _run_native_injection 一致：{"role":"user","content":[text, images...]}
    """
    listing = _evidence_text_listing(ev)
    if ev.media_kind == "audio":
        return {"role": "user", "content": listing}, "无帧", []
    frames = select_injection_frames(ev, max_frames=max(1, int(max_frames_per_turn)))
    parts: list[dict] = [{"type": "text", "text": listing}]
    used: list[str] = []
    for fid, path in frames:
        part = _image_part_for_frame(path, detail=detail)
        if part is not None:
            parts.append(part)
            used.append(f"{fid}:{path}")
    msg = {"role": "user", "content": parts}
    used_paths: list[str] = []
    for item in used:
        try:
            used_paths.append(item.split(":", 1)[1])
        except (IndexError, AttributeError):
            pass
    summary = f"{len(used_paths)} 帧"
    return msg, summary, used_paths


def evidence_from_dict(data: dict) -> VideoEvidence:
    """从持久化 dict 还原证据包（供工具/日志回读，不依赖 PyAV）。"""
    stream_data = data.get("stream") or {}
    info = StreamInfo(
        path=str(stream_data.get("path") or data.get("source") or ""),
        duration_ms=int(stream_data.get("duration_ms") or data.get("duration_ms") or 0),
        width=int(stream_data.get("width") or 0),
        height=int(stream_data.get("height") or 0),
        fps=float(stream_data.get("fps") or 0.0),
        has_audio=bool(stream_data.get("has_audio") or data.get("has_audio")),
    )
    ev = VideoEvidence(
        source=str(data.get("source") or ""),
        stream=info,
        work_dir=str(data.get("work_dir") or ""),
        media_kind=str(data.get("media_kind") or "video"),
        has_audio=bool(data.get("has_audio")),
        duration_ms=int(data.get("duration_ms") or info.duration_ms),
        summary=str(data.get("summary") or ""),
    )
    for f in data.get("frames") or []:
        ev.frames.append(EvidenceFrame(id=str(f.get("id") or ""), t_ms=int(f.get("t_ms") or 0),
                                       path=str(f.get("path") or "")))
    for e in data.get("events") or []:
        ev.events.append(EvidenceEvent(t_ms=int(e.get("t_ms") or 0), bbox=tuple(e.get("bbox") or ()),
                                       before=str(e.get("before") or ""), after=str(e.get("after") or ""),
                                       crop=str(e.get("crop") or ""), area=int(e.get("area") or 0)))
    for u in data.get("utterances") or []:
        ue = UtteranceEvidence(index=int(u.get("index") or 0), text=str(u.get("text") or ""),
                               t0_ms=int(u.get("t0_ms") or 0), t1_ms=int(u.get("t1_ms") or 0),
                               low_confidence=bool(u.get("low_confidence")))
        for f in u.get("frames") or []:
            ue.frames.append(EvidenceFrame(id=str(f.get("id") or ""), t_ms=int(f.get("t_ms") or 0),
                                           path=str(f.get("path") or "")))
        for e in u.get("events") or []:
            ue.events.append(EvidenceEvent(t_ms=int(e.get("t_ms") or 0), bbox=tuple(e.get("bbox") or ()),
                                           before=str(e.get("before") or ""), after=str(e.get("after") or ""),
                                           crop=str(e.get("crop") or ""), area=int(e.get("area") or 0)))
        ev.utterances.append(ue)
    return ev


def save_evidence(ev: VideoEvidence) -> str:
    """把证据包保存到工作目录 evidence.json（供日志、工具回读与刷新恢复）。"""
    if not ev.work_dir:
        return ""
    try:
        out = Path(ev.work_dir) / "evidence.json"
        payload = ev.to_dict()
        payload["stream"] = {
            "path": ev.stream.path,
            "duration_ms": ev.stream.duration_ms,
            "width": ev.stream.width,
            "height": ev.stream.height,
            "fps": ev.stream.fps,
            "has_audio": ev.stream.has_audio,
        }
        payload.setdefault("meta", "meta.json")
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(out).replace("\\", "/")
    except Exception:  # noqa: BLE001
        return ""


def task_dir_for_video(video_path: str | Path) -> Path | None:
    """按原视频路径查找最新的视频分析任务目录（spec 第 5 节），找不到返回 None。"""
    try:
        from wdclaude.video.analysis_store import find_task_dir

        found = find_task_dir(video_path)
        if found is not None and found.is_dir():
            return found
    except Exception:  # noqa: BLE001
        pass
    return None


def load_evidence(video_path: str | Path) -> VideoEvidence | None:
    """读取已保存的证据包（若存在）；先找视频分析任务目录，再兼容旧目录。"""
    try:
        work = task_dir_for_video(video_path)
        if work is not None:
            p = work / "evidence.json"
            if p.is_file():
                return evidence_from_dict(json.loads(p.read_text(encoding="utf-8")))
        old = work_dir_for(video_path)
        p = old / "evidence.json"
        if p.is_file():
            return evidence_from_dict(json.loads(p.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return None
    return None
