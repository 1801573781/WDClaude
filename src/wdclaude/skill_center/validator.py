"""技能字段与导入包校验（纯函数，违反规则抛 SkillError）。"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Dict, List

from . import errors
from .models import DEFAULT_ICON

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

MAX_DESCRIPTION = 200
MAX_ICON_CHARS = 4
MAX_CATEGORY = 20
MIN_INSTRUCTION = 5
MAX_INSTRUCTION = 2000

MAX_ZIP_ENTRIES = 500
MAX_ZIP_TOTAL_BYTES = 20 * 1024 * 1024
MAX_ZIP_FILE_BYTES = 5 * 1024 * 1024


def normalize_name(raw: str) -> str:
    """规范化技能名（去空白 + 小写）。"""

    return str(raw or "").strip().lower()


def validate_name(raw: str) -> str:
    """校验技能名，返回规范化名称。"""

    name = normalize_name(raw)
    if not name or not NAME_RE.match(name):
        raise errors.invalid_name()
    return name


def normalize_icon(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return DEFAULT_ICON
    if len(text) > MAX_ICON_CHARS:
        raise errors.invalid_fields(f"图标最多 {MAX_ICON_CHARS} 个字符")
    return text


def validate_description(raw: str) -> str:
    text = " ".join(str(raw or "").split())
    if len(text) > MAX_DESCRIPTION:
        raise errors.invalid_fields(f"描述不能超过 {MAX_DESCRIPTION} 个字符")
    return text


def validate_category(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) > MAX_CATEGORY:
        raise errors.invalid_fields(f"分类不能超过 {MAX_CATEGORY} 个字符")
    return text


def validate_instruction(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) < MIN_INSTRUCTION:
        raise errors.invalid_fields(f"指令模板至少 {MIN_INSTRUCTION} 个字符")
    if len(text) > MAX_INSTRUCTION:
        raise errors.invalid_fields(f"指令模板不能超过 {MAX_INSTRUCTION} 个字符")
    return text


def validate_create_fields(
    name: str, description: str, icon: str, category: str, instruction: str
) -> Dict[str, str]:
    """校验「创建技能」提交的字段，返回清理后的字典。"""

    return {
        "name": validate_name(name),
        "description": validate_description(description),
        "icon": normalize_icon(icon),
        "category": validate_category(category),
        "instruction": validate_instruction(instruction),
    }


def validate_zip_bytes(data: bytes) -> List[str]:
    """校验 zip 包：大小、条目数、单文件大小、路径安全、是否含 SKILL.md。

    返回需要解压的成员名列表（已过滤 __MACOSX 与目录项）。
    """

    if not data:
        raise errors.invalid_package("上传内容为空")
    if len(data) > MAX_ZIP_TOTAL_BYTES:
        raise errors.package_too_large(
            f"技能包超过上限（{MAX_ZIP_TOTAL_BYTES // 1024 // 1024} MB）"
        )
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise errors.invalid_package(f"不是有效的 zip 文件：{exc}") from exc

    with zf:
        infos = [i for i in zf.infolist() if not i.filename.endswith("/")]
        if len(infos) > MAX_ZIP_ENTRIES:
            raise errors.invalid_package(f"技能包条目数超过上限（{MAX_ZIP_ENTRIES}）")
        total = 0
        members: List[str] = []
        for info in infos:
            name = info.filename.replace("\\", "/")
            if name.startswith("__MACOSX/") or "/__MACOSX/" in name:
                continue
            if name.startswith("/") or ":" in name or ".." in name.split("/"):
                raise errors.invalid_package(f"技能包包含非法路径：{info.filename}")
            if info.file_size > MAX_ZIP_FILE_BYTES:
                raise errors.package_too_large(
                    f"技能包内文件过大：{info.filename}（上限 {MAX_ZIP_FILE_BYTES // 1024 // 1024} MB）"
                )
            total += int(info.file_size or 0)
            if total > MAX_ZIP_TOTAL_BYTES:
                raise errors.package_too_large(
                    f"技能包解压后超过上限（{MAX_ZIP_TOTAL_BYTES // 1024 // 1024} MB）"
                )
            members.append(info.filename)
        if not any(str(m).replace("\\", "/").rsplit("/", 1)[-1].lower() == "skill.md" for m in members):
            raise errors.invalid_package("技能包内缺少 SKILL.md 文件")
    return members
