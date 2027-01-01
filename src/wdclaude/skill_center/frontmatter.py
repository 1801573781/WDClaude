"""SKILL.md frontmatter 纯函数：解析 / 序列化 / 指令提取（不碰磁盘、无框架依赖）。"""

from __future__ import annotations

import re
from typing import Dict, List, Tuple

from .models import DEFAULT_ICON, DEFAULT_VERSION, SkillMeta

_FRONT_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
_KV_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_\- ]*?)\s*:\s*(.*)$")
_SECTION_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)

INSTRUCTION_SECTIONS = ("使用指令", "快速开始", "怎么用")


def _clean_value(raw: str) -> str:
    """清理 frontmatter 值：去行内注释、引号与首尾空白。"""

    value = str(raw or "").strip()
    # 行内注释：仅当 # 前有空白时视为注释（避免误伤 URL 片段等）
    idx = value.find(" #")
    if idx >= 0:
        value = value[:idx].rstrip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    return value.strip()


def parse(text: str) -> Tuple[Dict[str, str], str]:
    """解析 SKILL.md：返回 (frontmatter 键值字典, 正文)。

    无 frontmatter 或解析失败时返回 ({}, 原文)。
    """

    raw = str(text or "")
    match = _FRONT_RE.match(raw.lstrip("\ufeff"))
    if not match:
        return {}, raw
    yaml_text = match.group(1)
    body = raw.lstrip("\ufeff")[match.end():]

    result: Dict[str, str] = {}
    for line in yaml_text.replace("\r\n", "\n").split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        kv = _KV_RE.match(line.strip())
        if not kv:
            continue
        key = kv.group(1).strip()
        result[key] = _clean_value(kv.group(2))
    return result, body


def strip_frontmatter(text: str) -> str:
    """返回去掉 frontmatter 的正文。"""

    _, body = parse(text)
    return body


def _escape_value(value: str) -> str:
    text = " ".join(str(value or "").split())
    return text.replace('"', "'")


def dump(meta: SkillMeta, body: str) -> str:
    """把 SkillMeta + 正文序列化为 SKILL.md 文本（固定字段顺序）。"""

    tags = ",".join(str(t).strip() for t in (meta.tags or ()) if str(t).strip())
    lines: List[str] = ["---"]
    lines.append(f"name: {_escape_value(meta.name)}")
    lines.append(f"description: {_escape_value(meta.description)}")
    lines.append(f"icon: {_escape_value(meta.icon or DEFAULT_ICON)}")
    lines.append(f"category: {_escape_value(meta.category)}")
    lines.append(f"version: {_escape_value(meta.version or DEFAULT_VERSION)}")
    lines.append(f"tags: {_escape_value(tags)}")
    lines.append(f"instruction: {_escape_value(meta.instruction)}")
    lines.append("---")
    lines.append("")
    content = str(body or "").strip("\n")
    lines.append(content.rstrip() + "\n" if content else "")
    return "\n".join(lines)


def split_tags(raw: str) -> Tuple[str, ...]:
    """把 tags 字符串解析为元组（支持英文/中文逗号与顿号）。"""

    text = str(raw or "").strip()
    if not text:
        return ()
    parts = re.split(r"[,，、]", text)
    return tuple(p.strip() for p in parts if p.strip())


def extract_section(body: str, titles: Tuple[str, ...] = INSTRUCTION_SECTIONS) -> str:
    """提取正文中指定二级标题下的小节内容（到下一个二级标题为止）。"""

    text = str(body or "")
    if not text:
        return ""
    matches = list(_SECTION_RE.finditer(text))
    for idx, match in enumerate(matches):
        title = match.group(1).strip()
        if title in titles:
            start = match.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
            return text[start:end].strip()
    return ""


def extract_instruction(body: str, front: Dict[str, str]) -> str:
    """提取「试一试」注入模板：正文「## 使用指令」小节优先，其次 frontmatter.instruction。"""

    section = extract_section(body)
    if section:
        return section
    return str((front or {}).get("instruction") or "").strip()


def build_meta(front: Dict[str, str], body: str, fallback_name: str = "") -> SkillMeta:
    """由 frontmatter 字典 + 正文构建 SkillMeta（字段缺失给默认值）。"""

    name = str(front.get("name") or fallback_name or "").strip()
    description = str(front.get("description") or "").strip()
    icon = str(front.get("icon") or DEFAULT_ICON).strip() or DEFAULT_ICON
    category = str(front.get("category") or "").strip()
    version = str(front.get("version") or DEFAULT_VERSION).strip() or DEFAULT_VERSION
    tags = split_tags(front.get("tags", ""))
    instruction = extract_instruction(body, front)
    return SkillMeta(
        name=name,
        description=description,
        icon=icon,
        category=category,
        version=version,
        tags=tags,
        instruction=instruction,
    )
