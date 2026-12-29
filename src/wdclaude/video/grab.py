"""按指定时刻现场抽取一帧（PyAV，惰性导入）。

用途：video_grab 在视频尚未跑过证据管线时，也能取到指定时刻的帧。
输出到工作目录 frames/g_<ms>.jpg（与证据帧同一帧资产目录，供生命周期登记）。
"""
from __future__ import annotations

from pathlib import Path

from wdclaude.video.pipeline import work_dir_for
from wdclaude.video.probe import require_av


def grab_frame_at(video_path: str | Path, t_ms: int, *, max_edge: int = 1280, quality: int = 80) -> Path | None:
    """解码到最接近 t_ms 的帧并保存 JPEG，返回帧资产路径；失败返回 None。"""
    av = require_av()
    src = Path(str(video_path))
    if not src.is_file():
        return None
    work = work_dir_for(src)
    out_dir = work / "frames"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"g_{int(max(0, t_ms)):06d}.jpg"

    target_s = max(0, int(t_ms)) / 1000.0
    best_img = None
    best_delta = None
    container = av.open(str(src), mode="r")
    try:
        streams = list(container.streams.video)
        if not streams:
            return None
        stream = streams[0]
        tb = stream.time_base
        try:
            start_s = float(stream.start_time) * float(tb) if stream.start_time is not None else 0.0
        except Exception:  # noqa: BLE001
            start_s = 0.0
        for i, frame in enumerate(container.decode(stream)):
            ts_s = float(frame.pts) * float(tb) if frame.pts is not None else float(frame.time or 0)
            ts_s = ts_s - start_s
            delta = abs(ts_s - target_s)
            if best_delta is None or delta < best_delta:
                best_delta = delta
                best_img = frame.to_image()
                if delta < 0.02:
                    break
            elif ts_s > target_s + 1.0:
                break
            if i > 20000:
                break
    finally:
        try:
            container.close()
        except Exception:  # noqa: BLE001
            pass

    if best_img is None:
        return None
    try:
        w, h = best_img.size
        if max(w, h) > max_edge:
            scale = max_edge / max(w, h)
            best_img = best_img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
        best_img.convert("RGB").save(out_path, format="JPEG", quality=quality)
    except Exception:  # noqa: BLE001
        return None
    return out_path
