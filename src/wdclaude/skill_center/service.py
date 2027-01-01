"""技能服务：用例编排（唯一对外入口）。不依赖 Web 框架与 LLM 模块。"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

from . import errors, frontmatter, validator
from .importer import SkillImporter
from .models import (
    SkillCard,
    SkillDetail,
    SkillMeta,
    SkillRecord,
    SkillSource,
    SkillState,
    infer_category,
    label_for_category,
)
from .repository import SkillRepository
from .state_store import SkillStateStore

SummaryProvider = Callable[[List[SkillCard]], None]
ChangeCallback = Callable[[], None]


class SkillService:
    """技能读/写用例。线程安全（内部 RLock 保护写操作与回调通知顺序）。"""

    def __init__(
        self,
        repo: SkillRepository,
        state: SkillStateStore,
        importer: Optional[SkillImporter] = None,
        summary_provider: Optional[SummaryProvider] = None,
        on_change: Optional[List[ChangeCallback]] = None,
    ) -> None:
        self._repo = repo
        self._state = state
        self._importer = importer
        self._summary_provider = summary_provider
        self._on_change: List[ChangeCallback] = list(on_change or [])
        self._lock = threading.RLock()

    # ── 订阅 ──

    def subscribe(self, callback: ChangeCallback) -> None:
        if callback not in self._on_change:
            self._on_change.append(callback)

    def _notify_change(self) -> None:
        for cb in list(self._on_change):
            try:
                cb()
            except Exception:  # noqa: BLE001 - 单个订阅者失败不影响主流程
                continue

    # ── 记录 → 卡片 ──

    def _category_of(self, rec: SkillRecord) -> str:
        cat = str(rec.meta.category or "").strip()
        if cat:
            return cat
        return infer_category(rec.meta.name, rec.meta.description)

    def _to_card(self, rec: SkillRecord, state: SkillState) -> SkillCard:
        category = self._category_of(rec)
        return SkillCard(
            name=rec.meta.name,
            description=rec.meta.description,
            summary="",
            icon=rec.meta.icon,
            category=category,
            category_label=label_for_category(category),
            tags=list(rec.meta.tags or ()),
            source=rec.source.value,
            path=str(rec.dir_path).replace("\\", "/"),
            file=str(rec.file_path).replace("\\", "/"),
            enabled=bool(state.enabled),
            pinned=bool(state.pinned),
            usage_count=int(state.usage_count),
            last_used_at=str(state.last_used_at or ""),
            updated_at=str(rec.updated_at or ""),
            version=str(rec.meta.version or ""),
            instruction=str(rec.meta.instruction or ""),
        )

    def _all_cards(self) -> List[SkillCard]:
        records = self._repo.scan()
        states = self._state.get_all()
        cards = [self._to_card(rec, states.get(rec.meta.name, SkillState())) for rec in records]
        if cards and self._summary_provider is not None:
            try:
                self._summary_provider(cards)
            except Exception:  # noqa: BLE001 - 摘要失败不影响列表
                pass
        return cards

    # ── 排序 / 过滤 ──

    @staticmethod
    def _sort_cards(cards: List[SkillCard], sort: str) -> List[SkillCard]:
        key = str(sort or "comprehensive").strip().lower()
        if key == "usage":
            return sorted(cards, key=lambda c: (-int(c.usage_count), c.name.lower()))
        if key == "updated":
            return sorted(cards, key=lambda c: (c.updated_at or "", c.name.lower()), reverse=True)
        if key == "name":
            return sorted(cards, key=lambda c: c.name.lower())
        # comprehensive：置顶 → 使用次数 → 名称
        return sorted(
            cards,
            key=lambda c: (0 if c.pinned else 1, -int(c.usage_count), c.name.lower()),
        )

    @staticmethod
    def _match_query(card: SkillCard, q: str) -> bool:
        query = str(q or "").strip().lower()
        if not query:
            return True
        hay = " ".join(
            [card.name, card.description, card.summary, card.category_label, " ".join(card.tags)]
        ).lower()
        return query in hay

    def _categories(self, cards: List[SkillCard]) -> List[Dict[str, Any]]:
        counts: Dict[str, int] = {}
        labels: Dict[str, str] = {}
        for card in cards:
            key = card.category or "other"
            counts[key] = counts.get(key, 0) + 1
            labels[key] = card.category_label or label_for_category(key)
        result = [{"key": "all", "label": "全部", "count": len(cards)}]
        for key in sorted(counts, key=lambda k: (-counts[k], k)):
            result.append({"key": key, "label": labels.get(key, label_for_category(key)), "count": counts[key]})
        return result

    # ── 读 ──

    def list_cards(
        self,
        q: str = "",
        category: str = "",
        sort: str = "comprehensive",
        installed: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """技能列表：返回 {skills, categories, total, enabled_count, sort}。

        installed=True 仅返回项目级技能（本地安装/创建），内置技能只出现在全部里。
        """

        all_cards = self._all_cards()
        categories = self._categories(all_cards)
        cards = all_cards
        if installed:
            cards = [c for c in cards if c.source == SkillSource.PROJECT.value]
        cat = str(category or "").strip()
        if cat and cat.lower() != "all":
            cards = [c for c in cards if c.category == cat]
        cards = [c for c in cards if self._match_query(c, q)]
        cards = self._sort_cards(cards, sort)
        return {
            "skills": [c.to_dict() for c in cards],
            "categories": categories,
            "total": len(cards),
            "enabled_count": sum(1 for c in all_cards if c.enabled),
            "sort": str(sort or "comprehensive"),
        }

    def featured(self, limit: int = 4, offset: int = 0) -> List[SkillCard]:
        """精选技能：按使用次数排序后循环切片（offset 用于「换一批」）。"""

        cards = self._sort_cards(self._all_cards(), "usage")
        if not cards:
            return []
        size = max(1, int(limit or 4))
        start = int(offset or 0) % len(cards)
        picked: List[SkillCard] = []
        for i in range(min(size, len(cards))):
            picked.append(cards[(start + i) % len(cards)])
        return picked

    def detail(self, name: str) -> SkillDetail:
        rec = self._repo.get(name)
        state = self._state.get(rec.meta.name)
        card = self._to_card(rec, state)
        text = self._repo.read_text(rec)
        front, body = frontmatter.parse(text)
        return SkillDetail(card=card, content=text, body=body, metadata=dict(front))

    def l1_metadata(self, enabled_only: bool = True) -> List[Dict[str, str]]:
        """系统提示词用的 L1 元数据清单。"""

        cards = self._all_cards()
        if enabled_only:
            cards = [c for c in cards if c.enabled]
        return [
            {
                "name": c.name,
                "description": c.description or f"Skill: {c.name}",
                "path": c.path,
                "file": c.file,
            }
            for c in cards
        ]

    def enabled_names(self) -> List[str]:
        return [c.name for c in self._all_cards() if c.enabled]

    # ── 写 ──

    def create(
        self,
        name: str,
        description: str = "",
        icon: str = "",
        category: str = "",
        instruction: str = "",
    ) -> SkillCard:
        fields = validator.validate_create_fields(name, description, icon, category, instruction)
        meta = SkillMeta(
            name=fields["name"],
            description=fields["description"],
            icon=fields["icon"],
            category=fields["category"],
            instruction=fields["instruction"],
        )
        body = f"## 使用指令\n\n{fields['instruction']}\n"
        with self._lock:
            rec = self._repo.create(meta, body)
            self._state.update(rec.meta.name, enabled=True)
            self._notify_change()
            return self._to_card(rec, self._state.get(rec.meta.name))

    def import_zip(self, data: bytes, filename: str = "", overwrite: bool = False) -> List[SkillCard]:
        if self._importer is None:
            raise errors.import_failed("当前未启用技能导入器")
        with self._lock:
            records = self._importer.import_zip(data, filename=filename, overwrite=overwrite)
            self._notify_change()
            states = self._state.get_all()
            return [self._to_card(rec, states.get(rec.meta.name, SkillState())) for rec in records]

    def set_state(
        self,
        name: str,
        enabled: Optional[bool] = None,
        pinned: Optional[bool] = None,
    ) -> SkillCard:
        with self._lock:
            rec = self._repo.get(name)
            state = self._state.update(rec.meta.name, enabled=enabled, pinned=pinned)
            self._notify_change()
            return self._to_card(rec, state)

    def record_use(self, name: str) -> SkillCard:
        with self._lock:
            rec = self._repo.get(name)
            state = self._state.record_use(rec.meta.name)
            self._notify_change()
            return self._to_card(rec, state)

    def delete(self, name: str) -> None:
        with self._lock:
            rec = self._repo.get(name)
            self._repo.delete(rec)
            self._state.remove(rec.meta.name)
            self._notify_change()

    def batch(self, action: str, names: List[str]) -> List[Dict[str, Any]]:
        """批量操作：enable / disable / pin / unpin / delete；逐条返回结果。"""

        act = str(action or "").strip().lower()
        if act not in {"enable", "disable", "pin", "unpin", "delete"}:
            raise errors.invalid_fields(f"不支持的批量操作：{action}")
        results: List[Dict[str, Any]] = []
        for raw in list(names or []):
            name = str(raw or "").strip()
            if not name:
                continue
            try:
                with self._lock:
                    if act == "delete":
                        rec = self._repo.get(name)
                        self._repo.delete(rec)
                        self._state.remove(rec.meta.name)
                    else:
                        rec = self._repo.get(name)
                        if act == "enable":
                            self._state.update(rec.meta.name, enabled=True)
                        elif act == "disable":
                            self._state.update(rec.meta.name, enabled=False)
                        elif act == "pin":
                            self._state.update(rec.meta.name, pinned=True)
                        elif act == "unpin":
                            self._state.update(rec.meta.name, pinned=False)
                results.append({"name": name, "ok": True})
            except errors.SkillError as exc:
                results.append({"name": name, "ok": False, "error": exc.message, "code": exc.code})
        if any(item.get("ok") for item in results):
            self._notify_change()
        return results
