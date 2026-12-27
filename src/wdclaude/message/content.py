"""内容规范化工具（Computer Use 解耦层，设计稿第七章第 4 节）。

现状：api_messages 每条的 content 为字符串。支持截图必须允许 content 为
「文本 + 图像」的内容数组。本模块把 content 的读写收敛为一组纯函数：

- 字符串永远合法且行为不变（无图场景与今天完全等价）
- 只有 CU 的观察结果才产生数组形态
- 所有消费方（日志、历史裁剪、截断重试、末轮提醒、错误回传）统一走本模块

设计约束：本模块不依赖 config / cli / llm，纯函数，可被任意层安全导入。
"""

from __future__ import annotations

import copy
from typing import Any


# ------------------------------------------------------------------
# 形态判定
# ------------------------------------------------------------------
def is_content_array(content: Any) -> bool:
    """content 是否为 OpenAI 风格的内容数组（多模态形态）。"""
    return isinstance(content, list)


def is_text_part(part: Any) -> bool:
    """内容数组中的元素是否为文本段。"""
    return isinstance(part, dict) and part.get("type") in ("text", "input_text")


def is_image_part(part: Any) -> bool:
    """内容数组中的元素是否为图像段。"""
    return isinstance(part, dict) and part.get("type") in ("image_url", "input_image")


# ------------------------------------------------------------------
# 构造
# ------------------------------------------------------------------
def text_part(text: str) -> dict:
    """构造文本段（OpenAI chat completions 形态）。"""
    return {"type": "text", "text": "" if text is None else str(text)}


def image_part(image_url: str, detail: str = "") -> dict:
    """构造图像段。image_url 支持 data URL 或公网 URL。"""
    url_obj: dict = {"url": image_url}
    if detail:
        url_obj["detail"] = detail
    return {"type": "image_url", "image_url": url_obj}


def to_parts(content: Any) -> list:
    """把任意合法 content（str / list / None）规整为内容段列表。

    - str → [text_part(str)]（空串返回空列表）
    - list → 原样浅拷贝（过滤非法元素）
    - 其它 → 视为其字符串形态
    """
    if content is None:
        return []
    if is_content_array(content):
        return [p for p in content if isinstance(p, dict)]
    text = str(content)
    if text == "":
        return []
    return [text_part(text)]


# ------------------------------------------------------------------
# 归一化（保留形态）
# ------------------------------------------------------------------
def normalize(content: Any) -> Any:
    """归一化合法的 content。

    返回值语义：
    - 传入字符串（或 None / 数字等）→ 返回字符串（行为与今天完全一致）
    - 传入内容数组 → 返回清洗后的内容数组（过滤非法元素，去掉空文本段）
    """
    if content is None:
        return ""
    if is_content_array(content):
        parts = [copy.copy(p) for p in content if isinstance(p, dict)]
        # 去掉空文本段（避免空内容段干扰模型）
        cleaned = []
        for p in parts:
            if is_text_part(p) and not str(p.get("text", "")).strip():
                continue
            cleaned.append(p)
        return cleaned
    return str(content)


def normalize_message(msg: dict) -> dict:
    """对单条消息做 content 归一化（返回新 dict，不原地修改）。"""
    if not isinstance(msg, dict):
        return msg
    out = dict(msg)
    if "content" in out:
        out["content"] = normalize(out["content"])
    return out


# ------------------------------------------------------------------
# 只读取文本（日志 / 裁剪 / 兜底全部用它）
# ------------------------------------------------------------------
def text_of(content: Any, image_placeholder: str = "[image]") -> str:
    """提取 content 的纯文本形态。

    字符串 content 原样返回（零变化）；数组 content 按顺序拼接所有文本段，
    图像段替换为占位符（如 "[image]"），以便日志/记忆等纯文本消费方安全处理。
    """
    if content is None:
        return ""
    if not is_content_array(content):
        return str(content)
    chunks: list = []
    for p in content:
        if is_text_part(p):
            chunks.append(str(p.get("text", "")))
        elif is_image_part(p):
            chunks.append(image_placeholder)
    return "\n".join(c for c in chunks if c != "")


def has_image(content: Any) -> bool:
    """content 是否包含图像段。"""
    if not is_content_array(content):
        return False
    return any(is_image_part(p) for p in content)


def is_multimodal(content: Any) -> bool:
    """content 是否为多模态形态（数组且含图像段）。"""
    return has_image(content)


# ------------------------------------------------------------------
# 拼接
# ------------------------------------------------------------------
def join_text(content: Any, extra_text: str, separator: str = "\n") -> Any:
    """在 content 尾部追加文本。

    - 字符串 content → 字符串拼接（形态与行为都不变）
    - 数组 content → 追加一个文本段
    """
    if not is_content_array(content):
        base = "" if content is None else str(content)
        extra = "" if extra_text is None else str(extra_text)
        if not base:
            return extra
        if not extra:
            return base
        return base + separator + extra

    parts = [copy.copy(p) for p in content if isinstance(p, dict)]
    if extra_text:
        parts.append(text_part(extra_text))
    return parts


def strip_images(content: Any, replacement: str = "[历史帧截图已省略]") -> Any:
    """把内容数组中的图像段替换为文本占位（上下文预算裁剪用）。

    字符串 content 原样返回；数组 content 返回仅剩文本段的版本。
    若裁剪后没有任何段，返回空字符串（调用方应按字符串处理）。
    """
    if not is_content_array(content):
        return content if content is not None else ""
    chunks: list = []
    for p in content:
        if is_text_part(p):
            chunks.append(str(p.get("text", "")))
        elif is_image_part(p):
            chunks.append(replacement)
    if not chunks:
        return ""
    return "\n".join(c for c in chunks if c != "")


def messages_cost_text(messages: list) -> list:
    """批量提取消息列表的纯文本形态（供日志与记忆等纯文本消费方使用）。

    返回新列表：每条消息的 content 替换为 text_of(content)。
    """
    out = []
    for msg in messages or []:
        if isinstance(msg, dict) and "content" in msg:
            m = dict(msg)
            m["content"] = text_of(m.get("content"))
            out.append(m)
        else:
            out.append(msg)
    return out
