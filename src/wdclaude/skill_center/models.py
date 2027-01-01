"""技能中心领域模型（纯数据结构，无 I/O、无框架依赖）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Tuple


class SkillSource(str, Enum):
    """技能来源：项目目录（可写）或包内内置（只读）。"""

    PROJECT = "project"
    BUILTIN = "builtin"


DEFAULT_ICON = "🧩"
DEFAULT_VERSION = "1.0.0"


CATEGORY_LABELS: Dict[str, str] = {
    "office": "办公",
    "dev": "开发",
    "data": "数据分析",
    "content": "内容创作",
    "media": "多媒体",
    "finance": "金融",
    "automation": "自动化",
    "other": "其他",
}


# 内置技能没有 category 时，按名称关键字兜底归类
BUILTIN_CATEGORY_RULES: List[Tuple[Tuple[str, ...], str]] = [
    (("test", "code", "dev", "git", "browser", "computer", "web", "spider"), "dev"),
    (("ppt", "doc", "word", "excel", "sheet", "office", "finance", "media"), "office"),
    (("data", "analysis", "stat"), "data"),
    (("image", "video", "audio", "media"), "media"),
    (("research", "search"), "content"),
]


def label_for_category(key: str) -> str:
    """分类键 → 中文显示名（未知键原样显示，空键显示「未分类」）。"""

    text = str(key or "").strip()
    if not text:
        return "未分类"
    return CATEGORY_LABELS.get(text, text)


# 技能分类关键词规则（按顺序匹配，先命中先归类；覆盖中英文名称与描述）
CATEGORY_RULES: List[Tuple[str, Tuple[str, ...]]] = [
    (
        "finance",
        ("财务", "财报", "估值", "金融", "预算", "利润", "现金流", "投资回报", "成本", "roi", "npv", "irr"),
    ),
    (
        "media",
        ("生图", "生视频", "绘图", "海报", "配音", "视频", "音频", "图片", "图像", "minimax"),
    ),
    (
        "data",
        ("数据分析", "数据", "csv", "统计", "可视化", "清洗", "趋势", "报表", "占比", "json"),
    ),
    (
        "automation",
        (
            "桌面",
            "窗口",
            "点击",
            "截图",
            "uia",
            "automation",
            "computer use",
            "浏览器",
            "chrome",
            "网页",
            "自动化",
            "cua",
            "notepad",
        ),
    ),
    ("content", ("文档", "文章", "写作", "撰写", "笔记", "文案", "研究", "检索", "调研", "综述", "报告")),
    (
        "office",
        ("ppt", "幻灯片", "演示文稿", "word", "excel", "表格", "docx", "pptx", "周报", "会议纪要", "邮件", "办公"),
    ),
    (
        "dev",
        ("测试", "pytest", "test", "代码", "编码", "编程", "重构", "编译", "调试", "函数", "脚本", "lint", "git", "bug", "openspec"),
    ),
]


def infer_category(name: str, description: str = "") -> str:
    """按「技能名 + 描述」关键词推断分类（逻辑分类，不改动磁盘目录与 frontmatter）。"""

    hay = f"{name or ''} {description or ''}".lower()
    for cat, keywords in CATEGORY_RULES:
        if any(k in hay for k in keywords):
            return cat
    return infer_builtin_category(name)


def infer_builtin_category(name: str) -> str:
    """内置技能没有显式分类时的兜底分类（按名称关键字）。"""

    low = str(name or "").lower()
    for keys, cat in BUILTIN_CATEGORY_RULES:
        if any(k in low for k in keys):
            return cat
    return "other"


@dataclass(frozen=True)
class SkillMeta:
    """SKILL.md frontmatter 解析结果（只读）。"""

    name: str
    description: str = ""
    icon: str = DEFAULT_ICON
    category: str = ""
    version: str = DEFAULT_VERSION
    tags: Tuple[str, ...] = ()
    instruction: str = ""


@dataclass(frozen=True)
class SkillRecord:
    """仓库扫描得到的一条技能记录。"""

    meta: SkillMeta
    source: SkillSource
    dir_name: str
    dir_path: Path
    file_path: Path
    updated_at: str


@dataclass
class SkillState:
    """运行态（持久化在 skills_state.json）。"""

    enabled: bool = True
    pinned: bool = False
    usage_count: int = 0
    last_used_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "pinned": bool(self.pinned),
            "usage_count": int(self.usage_count),
            "last_used_at": str(self.last_used_at or ""),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SkillState":
        data = data if isinstance(data, dict) else {}
        try:
            usage = int(data.get("usage_count") or 0)
        except (TypeError, ValueError):
            usage = 0
        return cls(
            enabled=bool(data.get("enabled", True)),
            pinned=bool(data.get("pinned", False)),
            usage_count=max(0, usage),
            last_used_at=str(data.get("last_used_at") or ""),
        )


@dataclass
class SkillCard:
    """对外 DTO：技能卡片。"""

    name: str
    description: str = ""
    summary: str = ""
    icon: str = DEFAULT_ICON
    category: str = ""
    category_label: str = ""
    tags: List[str] = field(default_factory=list)
    source: str = SkillSource.BUILTIN.value
    path: str = ""
    file: str = ""
    enabled: bool = True
    pinned: bool = False
    usage_count: int = 0
    last_used_at: str = ""
    updated_at: str = ""
    version: str = DEFAULT_VERSION
    instruction: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SkillDetail:
    """对外 DTO：技能详情。"""

    card: SkillCard
    content: str = ""
    body: str = ""
    metadata: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "card": self.card.to_dict(),
            "content": self.content,
            "body": self.body,
            "metadata": dict(self.metadata),
        }
