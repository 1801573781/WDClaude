"""MiniMax 生图 / 生视频工具（image_generate / video_generate）。

- 图片：POST {host}/v1/images/generations（同步返回 url / b64_json，立即下载落盘）
- 视频：POST {host}/v2/video_generation（异步返回 task_id）
        -> GET {host}/v2/query/video_generation/{task_id} 轮询至 succeeded
        -> 下载 task.content.url 为 mp4

模型与密钥来自 model_key.yaml 的 media_gen 段（仅生图/生视频使用，不影响主模型选择）：
    media_gen:
      provider: "MiniMax"                      # 引用服务商节（api_key / base_url）
      image_model: "MiniMax-H3-Image-Highspeed"
      video_model: "MiniMax-H3-Highspeed"

参数类配置来自 config.yaml 的 media_gen 段（timeout / 轮询间隔与次数）。
"""
import base64
import logging
import time
from pathlib import Path

import requests

from wdclaude.paths import paths as _paths
from wdclaude.utility.config_loader import global_cfg

logger = logging.getLogger(__name__)

_DEFAULT_IMAGE_MODEL = "MiniMax-H3-Image-Highspeed"
_DEFAULT_VIDEO_MODEL = "MiniMax-H3-Highspeed"
_DEFAULT_HOST = "https://api.minimaxi.com"


def _cfg(key: str, default):
    cfg = getattr(global_cfg, "media_gen", None)
    if cfg is None:
        return default
    return getattr(cfg, key, default)


def _resolve_provider():
    """返回 (api_key, host)。配置不可用时抛 RuntimeError。"""
    provider = _cfg("provider", "MiniMax")
    section = getattr(global_cfg, provider, None)
    if section is None:
        raise RuntimeError(f"model_key.yaml 缺少服务商配置节: {provider}")
    api_key = str(getattr(section, "api_key", "") or "").strip()
    if not api_key or "在此填写" in api_key or set(api_key) == {"*"}:
        raise RuntimeError(f"服务商 {provider} 的 api_key 未配置")
    base_url = str(getattr(section, "base_url", "") or _DEFAULT_HOST).rstrip("/")
    # 视频 v2 接口挂在 host 根下（/v2/...），与 base_url 的 /v1 前缀不同，此处剥掉
    if base_url.endswith("/v1"):
        base_url = base_url[:-3]
    return api_key, base_url


def _headers(api_key: str) -> dict:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def _body_error(body: dict) -> str:
    """提取响应体中的业务错误（base_resp / error 两种形态）。"""
    if not isinstance(body, dict):
        return ""
    base_resp = body.get("base_resp")
    if isinstance(base_resp, dict) and base_resp.get("status_code") not in (0, None):
        return f"{base_resp.get('status_code')}: {base_resp.get('status_msg', '')}"
    error = body.get("error")
    if isinstance(error, dict):
        return f"{error.get('code', '')}: {error.get('message', '')}"
    return ""


def _output_dir() -> Path:
    d = _paths.code_output_dir
    d.mkdir(parents=True, exist_ok=True)
    return d


def _resolve_output_path(output_path: str, default_name: str) -> Path:
    if output_path:
        p = Path(output_path)
        if not p.is_absolute():
            p = _paths.b_root / p
    else:
        p = _output_dir() / default_name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _download(url: str, dest: Path, timeout: float) -> int:
    with requests.get(url, timeout=timeout, stream=True) as resp:
        resp.raise_for_status()
        size = 0
        with open(dest, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1 << 16):
                if chunk:
                    f.write(chunk)
                    size += len(chunk)
    return size


def _fmt_size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def _to_image_url(value: str) -> str:
    """把首帧图片参数转为接口可接受的 URL / data URI。"""
    if value.lower().startswith(("http://", "https://", "data:")):
        return value
    p = Path(value)
    if not p.is_absolute():
        p = _paths.b_root / p
    if not p.is_file():
        raise FileNotFoundError(f"首帧图片不存在: {p}")
    ext = p.suffix.lower().lstrip(".") or "png"
    if ext == "jpg":
        ext = "jpeg"
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:image/{ext};base64,{b64}"


def generate_image(params: dict) -> str:
    """调用 MiniMax 图片生成接口（同步）并落盘。返回给 LLM 的文本结果。"""
    prompt = (params.get("prompt") or "").strip()
    if not prompt:
        return "[ERROR] image_generate 缺少 prompt 参数。"
    try:
        api_key, host = _resolve_provider()
    except RuntimeError as e:
        return f"[ERROR] 生图配置不可用：{e}"

    model = _cfg("image_model", _DEFAULT_IMAGE_MODEL)
    n = int(params.get("n") or 1)
    output_format = params.get("output_format") or ""
    payload = {
        "model": model,
        "prompt": prompt,
        "n": max(1, min(n, 10)),
        "response_format": "url",
    }
    for k in ("aspect_ratio", "area", "size"):
        v = params.get(k)
        if v:
            payload[k] = v
    if output_format:
        payload["output_format"] = output_format
    timeout = float(_cfg("timeout", 600))

    try:
        resp = requests.post(f"{host}/v1/images/generations", headers=_headers(api_key),
                             json=payload, timeout=timeout)
        body = resp.json() if resp.content else {}
    except Exception as e:
        return f"[ERROR] 生图请求失败（模型 {model}）：{e}"

    if resp.status_code >= 400:
        err = _body_error(body) or resp.text[:300]
        return f"[ERROR] 生图失败（HTTP {resp.status_code}）：{err}"
    err = _body_error(body)
    if err:
        return f"[ERROR] 生图失败：{err}"

    items = body.get("data") or []
    if not items:
        return f"[ERROR] 生图返回为空：{str(body)[:300]}"

    ext = str(output_format or body.get("output_format") or "png").lower().lstrip(".")
    if ext == "jpg":
        ext = "jpeg"
    base_out = params.get("output_path") or ""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    saved = []
    failures = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if item.get("error"):
            e = item["error"]
            failures.append(f"{e.get('code', '')}: {e.get('message', '')}")
            continue
        default_name = f"image_{stamp}_{i + 1}.{ext}"
        if base_out:
            p = Path(base_out)
            if len(items) > 1:
                p = p.with_name(f"{p.stem}_{i + 1}{p.suffix}")
            dest = _resolve_output_path(str(p), default_name)
        else:
            dest = _resolve_output_path("", default_name)
        try:
            if item.get("url"):
                size = _download(item["url"], dest, timeout=timeout)
            elif item.get("b64_json"):
                raw = base64.b64decode(item["b64_json"])
                dest.write_bytes(raw)
                size = len(raw)
            else:
                failures.append("返回项既无 url 也无 b64_json")
                continue
        except Exception as e:
            failures.append(f"下载失败: {e}")
            continue
        saved.append(f"- {dest.resolve()}（{_fmt_size(size)}，尺寸 {item.get('size', '未知')}）")

    if not saved:
        return f"[ERROR] 图片生成未产出文件：{'; '.join(failures) or '未知原因'}"

    lines = [f"图片生成成功（模型 {model}，共 {len(saved)} 张）："] + saved
    if failures:
        lines.append("部分失败项：" + "；".join(failures))
    return "\n".join(lines)


def generate_video(params: dict) -> str:
    """调用 MiniMax 视频生成接口（异步）并轮询下载。返回给 LLM 的文本结果。"""
    prompt = (params.get("prompt") or "").strip()
    image = params.get("image") or ""
    if not prompt and not image:
        return "[ERROR] video_generate 至少需要 prompt 或 image 参数之一。"
    try:
        api_key, host = _resolve_provider()
    except RuntimeError as e:
        return f"[ERROR] 生视频配置不可用：{e}"

    model = _cfg("video_model", _DEFAULT_VIDEO_MODEL)
    try:
        duration = int(params.get("duration") or 6)
    except (TypeError, ValueError):
        duration = 6
    duration = max(4, min(duration, 15))

    content = []
    if prompt:
        content.append({"type": "text", "text": prompt})
    if image:
        try:
            content.append({
                "type": "image_url",
                "image_url": {"url": _to_image_url(image)},
                "role": "first_frame",
            })
        except Exception as e:
            return f"[ERROR] 首帧图片处理失败：{e}"

    payload = {
        "model": model,
        "content": content,
        "resolution": params.get("resolution") or "768P",
        "duration": duration,
        "ratio": params.get("ratio") or "16:9",
    }
    if params.get("generate_audio") is not None:
        payload["generate_audio"] = bool(params["generate_audio"])

    timeout = float(_cfg("timeout", 600))
    try:
        resp = requests.post(f"{host}/v2/video_generation", headers=_headers(api_key),
                             json=payload, timeout=timeout)
        body = resp.json() if resp.content else {}
    except Exception as e:
        return f"[ERROR] 创建视频任务失败（模型 {model}）：{e}"

    if resp.status_code >= 400:
        err = _body_error(body) or resp.text[:300]
        return f"[ERROR] 创建视频任务失败（HTTP {resp.status_code}）：{err}"
    err = _body_error(body)
    if err:
        return f"[ERROR] 创建视频任务失败：{err}"

    task = body.get("task") if isinstance(body.get("task"), dict) else {}
    task_id = body.get("task_id") or body.get("id") or task.get("id")
    if not task_id:
        return f"[ERROR] 未获取到 task_id：{str(body)[:300]}"

    # 轮询任务状态
    interval = float(_cfg("video_poll_interval", 5))
    max_attempts = int(_cfg("video_poll_max_attempts", 120))
    status = ""
    task_obj = {}
    finished = False
    for _ in range(max_attempts):
        time.sleep(interval)
        try:
            q = requests.get(f"{host}/v2/query/video_generation/{task_id}",
                             headers=_headers(api_key), timeout=timeout)
            qbody = q.json() if q.content else {}
        except Exception as e:
            logger.warning(f"视频任务 {task_id} 查询失败: {e}")
            continue
        if q.status_code >= 400:
            continue
        task_obj = qbody.get("task") if isinstance(qbody.get("task"), dict) else qbody
        status = str(task_obj.get("status") or "").lower()
        if status in ("succeeded", "failed", "cancelled"):
            finished = True
            break

    if not finished:
        return (f"[ERROR] 视频任务轮询超时（task_id={task_id}，已等待 "
                f"{interval * max_attempts:.0f} 秒），可稍后重试。")

    if status != "succeeded":
        err_info = task_obj.get("error") or {}
        msg = err_info.get("message", "") if isinstance(err_info, dict) else ""
        return f"[ERROR] 视频生成失败（status={status or 'unknown'}，task_id={task_id}）：{msg}"

    content_obj = task_obj.get("content")
    url = content_obj.get("url", "") if isinstance(content_obj, dict) else ""
    if not url:
        return f"[ERROR] 视频任务成功但未返回下载地址（task_id={task_id}）：{str(task_obj)[:300]}"

    stamp = time.strftime("%Y%m%d_%H%M%S")
    out = params.get("output_path")
    if out:
        dest = _resolve_output_path(str(Path(out)), f"video_{stamp}.mp4")
    else:
        dest = _resolve_output_path("", f"video_{stamp}.mp4")
    try:
        size = _download(url, dest, timeout=timeout)
    except Exception as e:
        return f"[ERROR] 视频下载失败（task_id={task_id}）：{e}"

    return "\n".join([
        f"视频生成成功（模型 {model}，task_id={task_id}）：",
        f"- {dest.resolve()}（{_fmt_size(size)}）",
        f"规格：{task_obj.get('resolution', payload['resolution'])} / "
        f"{task_obj.get('duration', duration)}s / 比例 {task_obj.get('ratio', payload['ratio'])}",
    ])
