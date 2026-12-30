"""视频工具（spec/video_audio_spec.md 第 10 章）：给主模型的「探头」。

- video_info(path)：返回时长、帧率、是否有音轨、关键帧数量、变化事件清单
- video_grab(path, t 或 t1/t2, region?)：按时刻/区间取帧（可裁剪局部），
  返回值是原生图像块 dict（role=user，content 为数组），复用 view_image 的
  登记与降级机制

约束：
- 两个工具的 path 参数都要通过沙箱校验（project_root / 工作区 / 永久允许目录）
- 帧图生命周期登记键是帧资产路径，不是视频 path
- 禁止 file_view 读取视频/音频（拦截在 tool_executor）
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from wdclaude.video.pipeline import (
    EvidenceFrame,
    VideoEvidence,
    _image_part_for_frame,
    load_evidence,
    work_dir_for,
)
from wdclaude.video.probe import VideoDependencyError, fmt_ts, probe

logger = logging.getLogger(__name__)

TOOL_INFO = "video_info"
TOOL_GRAB = "video_grab"


def _text_result(text: str) -> dict:
    return {"role": "user", "content": text}


def _guard_path(path: str) -> str | None:
    """沙箱校验：路径需在项目根/工作区/永久允许目录内；返回拒绝文本或 None。"""
    try:
        from wdclaude.llm_tool.tool_executor import _guard_code_write_path  # noqa: F401
    except Exception:  # noqa: BLE001
        pass
    try:
        from wdclaude.utility.llm_api_msg import project_root_mgr

        allowed, _reason = project_root_mgr.check_path_allowed(path)
        if allowed:
            return None
        try:
            from wdclaude.llm_tool.tool_executor import _is_in_workspace
            if _is_in_workspace(path):
                return None
        except Exception:  # noqa: BLE001
            pass
        if project_root_mgr.is_path_in_allowed_roots(path):
            return None
        # 未设置 project_root 时（无沙箱），允许访问已存在的文件，但给出提示
        if project_root_mgr.project_root is None:
            return None
        return (
            f"[BLOCKED] 视频路径不在允许的沙箱范围内：{path}\n"
            f"project_root={project_root_mgr.project_root}。请改用项目内的文件。"
        )
    except Exception:  # noqa: BLE001
        return None


def _parse_time_ms(value, duration_ms: int) -> int | None:
    """解析时间参数：秒数（12.9 / 00:12.9 / 12.9s）→ 毫秒。"""
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip().lower().rstrip("s")
    if text.startswith("ms:"):
        try:
            return max(0, int(float(text[3:])))
        except ValueError:
            return None
    if ":" in text:
        try:
            mm, ss = text.split(":", 1)
            return max(0, int((int(mm) * 60 + float(ss)) * 1000))
        except ValueError:
            return None
    try:
        return max(0, int(float(text) * 1000))
    except ValueError:
        return None


def _frames_around(ev: VideoEvidence, path: Path, t_ms: int, before: int = 1500, after: int = 1500) -> list[EvidenceFrame]:
    """取某时刻前后的帧：优先证据包里的帧；没有则按目录扫描帧资产。"""
    if ev.frames:
        inside = [f for f in ev.frames if t_ms - before <= f.t_ms <= t_ms + after]
        if inside:
            return sorted(inside, key=lambda f: f.t_ms)[:6]
        # 取最近的两帧
        return sorted(ev.frames, key=lambda f: abs(f.t_ms - t_ms))[:3]
    return []


def _scan_frame_dir(path: Path) -> list[EvidenceFrame]:
    """从任务目录（或旧工作目录）frames/ 扫描已落盘帧资产（文件名 f_<ms>.jpg）。"""
    try:
        from wdclaude.video.pipeline import task_dir_for_video

        work = task_dir_for_video(path) or work_dir_for(path)
        frames_dir = work / "frames"
        if not frames_dir.is_dir():
            return []
        out: list[EvidenceFrame] = []
        for i, p in enumerate(sorted(frames_dir.glob("f_*.jpg")), 1):
            try:
                ms = int(p.stem.split("_", 1)[1])
            except (ValueError, IndexError):
                ms = 0
            out.append(EvidenceFrame(id=f"F{i}", t_ms=ms, path=str(p).replace("\\", "/")))
        return out
    except Exception:  # noqa: BLE001
        return []


def run_video_info(params: dict) -> dict:
    """video_info 工具：读流信息 + 已有证据（变化事件清单）。"""
    path = str(params.get("path", "") or "").strip()
    if not path:
        return _text_result("[video_info] 缺少必填参数 path（视频绝对路径）")
    denied = _guard_path(path)
    if denied:
        return _text_result(denied)
    src = Path(path)
    if not src.is_file():
        return _text_result(f"[video_info] 视频文件不存在: {path}")
    try:
        info = probe(src)
    except VideoDependencyError as exc:
        return _text_result(f"[video_info] {exc}")
    except Exception as exc:  # noqa: BLE001
        return _text_result(f"[video_info] 探测失败: {exc}")

    lines = [info.to_text()]
    ev = load_evidence(src)
    if ev is not None:
        lines.append(f"关键帧: {len(ev.frames)} 个；变化事件: {len(ev.events)} 个；语音句: {len(ev.utterances)} 句")
        if ev.events:
            lines.append("变化事件清单：")
            for i, e in enumerate(ev.events[:40], 1):
                bbox = f"{e.bbox[0]},{e.bbox[1]},{e.bbox[2]},{e.bbox[3]}" if e.bbox else ""
                extra = f"，特写 {Path(e.crop).name}" if e.crop else ""
                lines.append(f"  E{i}. t={fmt_ts(e.t_ms)} ({e.t_ms}ms) bbox=({bbox}){extra}")
        if ev.utterances:
            lines.append("语音转写清单：")
            for u in ev.utterances[:40]:
                fr = ", ".join(f"{f.id}@{fmt_ts(f.t_ms)}" for f in u.frames) or "无帧"
                lines.append(f"  {u.index}. [{fmt_ts(u.t0_ms)} - {fmt_ts(u.t1_ms)}] 「{u.text}」 帧: {fr}")
    else:
        frame_dir_frames = _scan_frame_dir(src)
        if frame_dir_frames:
            lines.append(f"已有抽帧资产: {len(frame_dir_frames)} 个（尚未生成证据包）")
        else:
            lines.append("尚未处理（无证据包）。可调用 video_grab 取指定时刻的帧。")
    lines.append(f"提示：按时刻取帧用 <video_grab path=\"{path}\" t=\"12.9\"/>；按区间用 t1/t2。")
    return _text_result("\n".join(lines))


def run_video_grab(params: dict) -> dict:
    """video_grab 工具：按时刻/区间取帧，返回原生图像块（role=user，content 数组）。"""
    path = str(params.get("path", "") or "").strip()
    if not path:
        return _text_result("[video_grab] 缺少必填参数 path（视频绝对路径）")
    denied = _guard_path(path)
    if denied:
        return _text_result(denied)
    src = Path(path)
    if not src.is_file():
        return _text_result(f"[video_grab] 视频文件不存在: {path}")

    ev = load_evidence(src)
    frame_dir = work_dir_for(src) / "frames"
    frames = _frames_around(ev, src, 0) if ev is not None and False else []
    all_frames = ev.frames if (ev is not None and ev.frames) else _scan_frame_dir(src)

    # 参数：t（单点）或 t1/t2（区间）；也接受 t0
    t_raw = params.get("t") or params.get("time") or params.get("t0") or params.get("t1")
    t2_raw = params.get("t2") or params.get("end")
    t_ms = _parse_time_ms(t_raw, 0)
    t2_ms = _parse_time_ms(t2_raw, 0)

    if t_ms is None and t2_ms is None:
        # 未给时刻：取已有帧样例（最多 3 帧）
        chosen = all_frames[:3]
        anchor_text = "未指定时刻，返回最早的关键帧样例"
    elif t_ms is not None and t2_ms is not None and t2_ms > t_ms:
        chosen = [f for f in all_frames if t_ms <= f.t_ms <= t2_ms][:6] or sorted(all_frames, key=lambda f: abs(f.t_ms - t_ms))[:3]
        anchor_text = f"区间 {fmt_ts(t_ms)} - {fmt_ts(t2_ms)}"
    else:
        t_ms = t_ms if t_ms is not None else t2_ms
        chosen = sorted(all_frames, key=lambda f: abs(f.t_ms - t_ms))[:3]
        anchor_text = f"时刻 t={fmt_ts(t_ms)}（{t_ms}ms）"

    # 没有任何已落盘帧：现场抽取该时刻的一帧（PyAV，惰性）
    if not chosen:
        try:
            from wdclaude.video.grab import grab_frame_at

            frame_path = grab_frame_at(src, t_ms or 0)
            if frame_path:
                chosen = [EvidenceFrame(id="G1", t_ms=t_ms or 0, path=str(frame_path).replace("\\", "/"))]
        except VideoDependencyError as exc:
            return _text_result(f"[video_grab] {exc}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"video_grab 现场抽帧失败: {exc}")

    if not chosen:
        return _text_result(
            f"[video_grab] 未找到可用帧（{anchor_text}）。该视频可能尚未处理，或已是纯音频文件。"
        )

    # region 裁剪（归一化坐标 x0,y0,x1,y1；对最近一帧裁剪）
    region_raw = str(params.get("region", "") or "").strip()
    detail = str(params.get("detail", "") or "")
    if not detail:
        try:
            from wdclaude.utility.config_loader import global_cfg

            detail = str(getattr(getattr(global_cfg, "vision", None), "detail", "high") or "high")
        except Exception:  # noqa: BLE001
            detail = "high"

    crop_path = ""
    if region_raw:
        try:
            from wdclaude.vision.image_processor import crop_and_zoom, parse_region

            box = parse_region(region_raw)
            crop_path = str(crop_and_zoom(Path(chosen[-1].path), box)).replace("\\", "/")
            chosen.append(EvidenceFrame(id="C1", t_ms=chosen[-1].t_ms, path=crop_path))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"video_grab region 裁剪失败，忽略: {exc}")

    text_lines = [
        f"[TOOL_RESULT] video_grab {Path(path).name} {anchor_text}",
    ]
    for f in chosen:
        text_lines.append(f"- {f.id} t={fmt_ts(f.t_ms)} ({f.t_ms}ms) 帧资产: {f.path}")
    if crop_path:
        text_lines.append(f"- C1 局部特写: {crop_path}（region={region_raw}）")
    text_lines.append("[说明] 本工具返回的帧图已作为图像段注入；生命周期登记键为帧资产路径（非视频路径）。")

    parts: list[dict] = [{"type": "text", "text": "\n".join(text_lines)}]
    for f in chosen:
        part = _image_part_for_frame(f.path, detail=detail)
        if part is not None:
            parts.append(part)
    return {"role": "user", "content": parts}
