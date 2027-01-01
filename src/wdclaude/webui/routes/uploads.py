"""文件上传路由：把拖进输入框的文件先落盘，再把路径插入消息。

不使用 multipart 表单（避免引入 python-multipart 依赖）：请求体直接是文件的
原始二进制，文件名通过 query 参数 ``filename`` 传入。

落盘位置：``.wdclaude/webui/uploads/<时间戳>_<文件名>``（已在项目沙箱内，
后续 LLM 可直接用 file_view / view_image 读取）。
"""

from __future__ import annotations

import re
import time
from typing import Any

from fastapi import APIRouter, Request

from ..storage import uploads_dir
from .common import error, ok, require_auth

__all__ = ["router"]

router = APIRouter(prefix="/api", tags=["uploads"])

MAX_UPLOAD_BYTES = 200 * 1024 * 1024
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _clean_name(raw: str) -> str:
    """取出纯文件名并清理 Windows 非法字符。"""

    name = str(raw or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    name = _BAD_CHARS.sub("_", name).strip(". ")
    if not name:
        name = "upload.bin"
    return name[:120]


@router.post("/upload")
async def upload_file(request: Request, filename: str = "") -> Any:
    """接收文件原始内容并落盘，返回可写入消息的绝对路径。"""

    deny = require_auth(request)
    if deny:
        return deny

    try:
        data = await request.body()
    except Exception as exc:  # noqa: BLE001
        return error("READ_FAILED", f"读取上传内容失败：{exc}", status=400)
    if not data:
        return error("EMPTY_FILE", "文件内容为空", status=400)
    if len(data) > MAX_UPLOAD_BYTES:
        limit_mb = MAX_UPLOAD_BYTES // 1024 // 1024
        return error("TOO_LARGE", f"文件超过上限（{limit_mb} MB）", status=413)

    name = _clean_name(filename)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target_dir = uploads_dir()
    target = target_dir / f"{stamp}_{name}"
    index = 1
    while target.exists():
        index += 1
        target = target_dir / f"{stamp}_{index}_{name}"

    try:
        target.write_bytes(data)
    except OSError as exc:
        return error("WRITE_FAILED", f"保存文件失败：{exc}", status=500)

    payload = {
        "name": name,
        "path": str(target).replace("\\", "/"),
        "size": len(data),
    }
    # 视频/音频探测（可选：PyAV 未安装时跳过，不影响上传成功）
    media_ext = target.suffix.lower()
    if media_ext in (".mp4", ".mkv", ".webm", ".mov", ".wav", ".mp3", ".m4a", ".flac", ".ogg", ".weba"):
        try:
            from wdclaude.video.probe import probe

            info = probe(target)
            has_video = info.video_stream_index is not None and info.width > 0 and info.height > 0
            media = {
                "kind": "video" if has_video else "audio",
                "duration_ms": info.duration_ms,
                "has_audio": info.has_audio,
            }
            if has_video:
                media.update({
                    "width": info.width,
                    "height": info.height,
                    "fps": round(info.fps, 2),
                })
            else:
                media.update({
                    "audio_rate": info.audio_rate,
                    "audio_channels": info.audio_channels,
                })
            payload["media"] = media
        except Exception:  # noqa: BLE001 - 依赖缺失或格式不识别时保持静默
            fallback_kind = "audio" if media_ext in (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".weba") else "video"
            payload["media"] = {"kind": fallback_kind, "probe": "skipped"}

    return ok(payload)
