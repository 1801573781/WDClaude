"""第三层：画面 → 去重关键帧 + 帧差变化事件（spec/video_audio_spec.md 第 6 章）。

屏幕录制的两个信号源：
1. 关键帧去重：感知哈希（dHash）或直方图差，画面未变则跳过；场景切换补一帧
2. 变化事件：帧差得到变化时刻 + 变化区域 bbox + 变化前后帧
   —— 这是「你指着这个按钮」的客观证据

所有帧时间用 PTS 归一化到「视频第 0 帧 = 0ms」坐标系；帧图统一缩到
配置尺寸并存为 JPEG（每张不超过主模型 1024 token 上限）。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from wdclaude.video.probe import fmt_ts, require_av, require_numpy


@dataclass
class Frame:
    """关键帧（已落盘的帧资产）。"""

    id: str                    # F1 / F2 ...
    t_ms: int
    path: str                  # 帧资产绝对路径（正斜杠）
    width: int = 0
    height: int = 0

    def to_dict(self) -> dict:
        return {"id": self.id, "t_ms": self.t_ms, "t": fmt_ts(self.t_ms), "path": self.path}


@dataclass
class ChangeEvent:
    """变化事件：帧差突变的时刻与包围盒。"""

    t_ms: int
    bbox: tuple[int, int, int, int]   # x0,y0,x1,y1（原帧像素坐标）
    before_path: str
    after_path: str
    crop_path: str = ""
    area: int = 0

    def to_dict(self) -> dict:
        return {
            "t_ms": self.t_ms,
            "t": fmt_ts(self.t_ms),
            "bbox": list(self.bbox),
            "area": self.area,
            "before": self.before_path,
            "after": self.after_path,
            "crop": self.crop_path,
        }


@dataclass
class FrameScan:
    """抽帧扫描结果。"""

    frames: list[Frame] = field(default_factory=list)
    events: list[ChangeEvent] = field(default_factory=list)
    fps_used: float = 0.0


def _dhash(img) -> str:
    """8x8 灰度差分哈希（dHash）。"""
    small = img.convert("L").resize((9, 8))
    px = list(small.getdata())
    bits = []
    for row in range(8):
        for col in range(8):
            left = px[row * 9 + col]
            right = px[row * 9 + col + 1]
            bits.append("1" if left > right else "0")
    return "".join(bits)


def _hamming(a: str, b: str) -> int:
    if len(a) != len(b):
        return 64
    return sum(1 for x, y in zip(a, b) if x != y)


def _hist_diff(a, b) -> float:
    """灰度直方图差（0~1，越大越不同）。"""
    np = require_numpy()
    arr_a = np.asarray(a.convert("L").resize((64, 64)), dtype=float)
    arr_b = np.asarray(b.convert("L").resize((64, 64)), dtype=float)
    diff = abs(arr_a.mean() - arr_b.mean()) / 255.0
    return float(min(1.0, diff))


def _fit_jpeg(img, out_path: Path, width: int, height: int, quality: int) -> tuple[int, int]:
    """缩放并保存 JPEG（保持比例，最长边不超过配置尺寸）。"""
    w, h = img.size
    if w <= 0 or h <= 0:
        return 0, 0
    scale = min(width / w, height / h, 1.0)
    if scale < 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, format="JPEG", quality=quality)
    return img.size[0], img.size[1]


def _frame_key(path: str) -> str:
    return hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:8]


def scan_frames(
    video_path: str | Path,
    frames_dir: str | Path,
    *,
    dedup_threshold: float = 0.98,
    scene_threshold: float = 0.35,
    change_bbox_min_area: int = 400,
    max_frames: int = 160,
    frame_width: int = 1280,
    frame_height: int = 720,
    jpeg_quality: int = 80,
    sample_max_edge: int = 320,
    max_static_interval_ms: int = 2000,
    on_progress=None,
    check_interrupt=None,
) -> FrameScan:
    """遍历视频帧：去重保留关键帧，检测帧差变化事件。

    - 采样解码：只对需要的时间点解码（按 PTS 过滤）
    - 帧差：相邻保留帧在小图上计算灰度差，得到变化区域 bbox
    - 输出帧资产落盘到 frames_dir（<video 同名>_frames/f_<ms>.jpg）
    """
    av = require_av()
    np = require_numpy()

    src = Path(str(video_path))
    out_dir = Path(str(frames_dir))
    out_dir.mkdir(parents=True, exist_ok=True)

    scan = FrameScan()
    container = av.open(str(src), mode="r")
    try:
        streams = list(container.streams.video)
        if not streams:
            return scan
        stream = streams[0]
        tb = stream.time_base
        start_s = _stream_start_seconds(stream)

        last_hash = ""
        last_small = None
        last_small_size = (0, 0)
        last_frame_img = None
        last_ts_ms = 0
        last_saved: Frame | None = None
        for frame in container.decode(stream):
            if check_interrupt is not None and check_interrupt():
                break
            if frame.pts is None and tb is None:
                continue
            ts_s = float(frame.pts) * float(tb) if frame.pts is not None else float(frame.time or 0)
            ts_ms = max(0, int(round((ts_s - start_s) * 1000)))

            img = frame.to_image()
            if img.size[0] <= 0 or img.size[1] <= 0:
                continue

            # 小图用于去重和帧差（保持宽高比，bbox 反算才不错位）
            small = _small_copy(img, sample_max_edge)
            small_size = small.size
            sx = small_size[0] / float(max(1, img.size[0]))
            sy = small_size[1] / float(max(1, img.size[1]))
            small_min_area = max(1, int(change_bbox_min_area * sx * sy))
            cur_hash = _dhash(small)
            changed = False
            if last_hash:
                similarity = 1.0 - (_hamming(last_hash, cur_hash) / 64.0)
                hist = _hist_diff(last_small, small) if last_small is not None else 0.0
                changed = (similarity < dedup_threshold) or (hist >= scene_threshold)
            else:
                changed = True

            # 静态画面强制采样：画面长时间无变化（人说话、指屏幕但没动）时，
            # 每 max_static_interval_ms 保留一帧，保证语音时间窗内也有真实时刻的画面
            static_forced = False
            if not changed and max_static_interval_ms > 0 and last_saved is not None:
                if ts_ms - last_ts_ms >= max_static_interval_ms:
                    static_forced = True
                    changed = True

            if changed:
                fname = f"f_{ts_ms:06d}.jpg"
                frame_path = out_dir / fname
                w, h = _fit_jpeg(img, frame_path, frame_width, frame_height, jpeg_quality)
                new_frame = Frame(id=f"F{len(scan.frames) + 1}", t_ms=ts_ms, path=str(frame_path).replace("\\", "/"), width=w, height=h)
                scan.frames.append(new_frame)

                # 变化事件：仅对真实变化（非静态强制采样）定位变化区域
                if (not static_forced) and last_frame_img is not None and last_small is not None:
                    bbox_small, area_small = _diff_bbox(last_small, small, small_min_area, np)
                    if bbox_small is not None:
                        # 换算回原图像素坐标（供证据文本与裁剪使用）
                        ow, oh = img.size
                        bbox = (
                            int(bbox_small[0] / max(1, small_size[0]) * ow),
                            int(bbox_small[1] / max(1, small_size[1]) * oh),
                            int(bbox_small[2] / max(1, small_size[0]) * ow),
                            int(bbox_small[3] / max(1, small_size[1]) * oh),
                        )
                        area = int(area_small / max(1e-6, sx * sy))
                        crop_path = out_dir / f"c_{ts_ms:06d}.jpg"
                        try:
                            _save_bbox_crop(img, bbox, crop_path, (ow, oh), frame_width, frame_height, jpeg_quality)
                        except Exception:  # noqa: BLE001
                            crop_path = None
                        prev_frame_path = last_saved.path if last_saved is not None else ""
                        scan.events.append(
                            ChangeEvent(
                                t_ms=ts_ms,
                                bbox=bbox,
                                before_path=prev_frame_path,
                                after_path=new_frame.path,
                                crop_path=str(crop_path).replace("\\", "/") if crop_path else "",
                                area=area,
                            )
                        )

                last_hash = cur_hash
                last_small = small
                last_small_size = small_size
                last_frame_img = img
                last_ts_ms = ts_ms
                last_saved = new_frame

                if on_progress is not None:
                    try:
                        on_progress(min(1.0, len(scan.frames) / max(1, max_frames)))
                    except Exception:  # noqa: BLE001
                        pass
                if len(scan.frames) >= max_frames:
                    break
    finally:
        try:
            container.close()
        except Exception:  # noqa: BLE001
            pass

    scan.fps_used = 0.0
    return scan


def _small_copy(img, max_edge: int):
    """等比缩小到最长边不超过 max_edge（用于去重/帧差采样）。"""
    w, h = img.size
    scale = min(1.0, float(max_edge) / max(1, max(w, h)))
    if scale >= 1.0:
        return img
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))))


def _stream_start_seconds(stream) -> float:
    try:
        st = stream.start_time
        if st is None:
            return 0.0
        return float(st) * float(stream.time_base)
    except Exception:  # noqa: BLE001
        return 0.0


def _diff_bbox(small_a, small_b, min_area: int, np) -> tuple[tuple[int, int, int, int] | None, int]:
    """帧差得到变化区域 bbox（小图坐标系）。

    返回的 bbox 是「小图像素坐标」，调用方换算回原图；min_area 由调用方
    按小图缩放比例折算后传入。
    """
    try:
        a = np.asarray(small_a.convert("L"), dtype=float)
        b = np.asarray(small_b.convert("L"), dtype=float)
        if a.shape != b.shape:
            return None, 0
        diff = abs(a - b)
        mask = diff > 18
        area = int(mask.sum())
        if area < max(1, int(min_area // 4)):
            return None, area
        ys, xs = mask.nonzero()
        if len(xs) == 0:
            return None, 0
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        h, w = mask.shape
        x0 = max(0, x0 - 2)
        y0 = max(0, y0 - 2)
        x1 = min(w, x1 + 2)
        y1 = min(h, y1 + 2)
        return (x0, y0, x1, y1), area
    except Exception:  # noqa: BLE001
        return None, 0


def _save_bbox_crop(img, bbox, out_path: Path, small_size: tuple, frame_width: int, frame_height: int, quality: int) -> None:
    """按 bbox（原图像素坐标）裁剪原图对应区域并保存特写。"""
    try:
        sw, sh = img.size
        x0, y0, x1, y1 = bbox
        rx0 = max(0, int(x0) - 12)
        ry0 = max(0, int(y0) - 12)
        rx1 = min(sw, int(x1) + 12)
        ry1 = min(sh, int(y1) + 12)
        if rx1 - rx0 < 4 or ry1 - ry0 < 4:
            return
        crop = img.crop((rx0, ry0, rx1, ry1))
        cw, ch = crop.size
        scale = min(frame_width / cw, frame_height / ch, 1.0)
        if scale < 1.0:
            crop = crop.resize((max(1, int(cw * scale)), max(1, int(ch * scale))))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        crop.convert("RGB").save(out_path, format="JPEG", quality=quality)
    except Exception:  # noqa: BLE001
        pass
