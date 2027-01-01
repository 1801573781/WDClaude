"""技能描述简短摘要：首次调用大模型生成并缓存到 B/.wdclaude/cache。

技能列表的悬停 tooltip 展示完整 description，列表行内只展示简短摘要。
摘要按技能名缓存，description 变更时自动重新生成；大模型不可用时降级为截断文本。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Dict, List

from wdclaude.paths import paths

logger = logging.getLogger(__name__)

_CACHE_FILE = "skill_summaries.json"
_MAX_SUMMARY_CHARS = 20


def _cache_path():
    return paths.cache_dir / _CACHE_FILE


def _load_cache() -> Dict[str, Dict[str, str]]:
    path = _cache_path()
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_cache(cache: Dict[str, Dict[str, str]]) -> None:
    try:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入技能摘要缓存失败: %s", exc)


def _desc_hash(desc: str) -> str:
    return hashlib.sha1(desc.encode("utf-8")).hexdigest()


def _fallback_summary(desc: str) -> str:
    text = " ".join(str(desc or "").split())
    if len(text) <= _MAX_SUMMARY_CHARS:
        return text
    return text[:_MAX_SUMMARY_CHARS] + "…"


def _build_prompt(items: List[Dict[str, str]]) -> str:
    lines = [
        "你是技能摘要助手。请根据下面的技能描述，为每个技能生成一句简短中文说明：",
        "- 不超过 18 个汉字，简洁直白，突出该技能能做什么；",
        "- 不要重复技能名，不要以句号结尾；",
        "- 严格按「序号|摘要」格式逐行输出，每行一个，不要输出其他内容。",
        "",
    ]
    for idx, item in enumerate(items, start=1):
        desc = " ".join(str(item.get("description") or "").split())
        lines.append(f"{idx}. 技能名：{item.get('name', '')}")
        lines.append(f"   完整描述：{desc}")
    return "\n".join(lines)


def _parse_response(text: str, total: int) -> Dict[int, str]:
    result: Dict[int, str] = {}
    if not text:
        return result
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^(\d+)\s*[|｜:：]\s*(.+)$", line)
        if not match:
            continue
        idx = int(match.group(1))
        summary = match.group(2).strip().strip("。；;，,")
        if 1 <= idx <= total and summary:
            if len(summary) > _MAX_SUMMARY_CHARS:
                summary = summary[:_MAX_SUMMARY_CHARS]
            result[idx] = summary
    return result


def attach_skill_summaries(skills: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """为每个技能附加 summary 字段并缓存。"""
    if not skills:
        return skills

    cache = _load_cache()
    pending: List[Dict[str, str]] = []
    for item in skills:
        name = str(item.get("name") or "")
        desc = str(item.get("description") or "")
        entry = cache.get(name)
        if entry and entry.get("hash") == _desc_hash(desc) and entry.get("summary"):
            continue
        pending.append({"name": name, "description": desc})

    if pending:
        generated: Dict[str, str] = {}
        try:
            from wdclaude.query.chat_llm import simple_chat

            prompt = _build_prompt(pending)
            text = simple_chat(
                prompt,
                temperature=0.3,
                max_tokens=2048,
                query="技能摘要",
                turn="SKILL_SUMMARY",
                timeout=60,
            )
            parsed = _parse_response(text, len(pending))
            for idx, item in enumerate(pending, start=1):
                generated[item["name"]] = parsed.get(idx, "")
        except Exception as exc:  # noqa: BLE001
            logger.warning("大模型生成技能摘要失败: %s", exc)

        for item in pending:
            desc = item["description"]
            summary = generated.get(item["name"]) or _fallback_summary(desc)
            cache[item["name"]] = {
                "hash": _desc_hash(desc),
                "summary": summary,
            }
        _save_cache(cache)

    result: List[Dict[str, Any]] = []
    for item in skills:
        copied = dict(item)
        name = str(item.get("name") or "")
        desc = str(item.get("description") or "")
        entry = cache.get(name) or {}
        summary = entry.get("summary") if entry.get("hash") == _desc_hash(desc) else ""
        copied["summary"] = summary or _fallback_summary(desc)
        result.append(copied)
    return result
