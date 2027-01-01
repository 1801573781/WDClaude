"""技能仓库：两级目录（项目技能 / 包内置技能）的扫描、读取、创建、删除。"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional

from . import errors, frontmatter
from .models import SkillMeta, SkillRecord, SkillSource


def _iso_from_ts(ts: float) -> str:
    """mtime → UTC ISO8601 字符串。"""

    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


class SkillRepository:
    """技能文件访问的唯一入口（不感知业务状态，只做 I/O）。"""

    def __init__(self, project_dir: Path, builtin_dir: Path) -> None:
        self._project_dir = Path(project_dir)
        self._builtin_dir = Path(builtin_dir)

    # ── 属性 ──

    @property
    def project_dir(self) -> Path:
        return self._project_dir

    @property
    def builtin_dir(self) -> Path:
        return self._builtin_dir

    # ── 扫描 ──

    def _scan_dir(self, root: Path, source: SkillSource) -> List[SkillRecord]:
        records: List[SkillRecord] = []
        if not root.exists() or not root.is_dir():
            return records
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return records
        for skill_dir in entries:
            if not skill_dir.is_dir():
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                continue
            try:
                text = skill_md.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            front, body = frontmatter.parse(text)
            meta = frontmatter.build_meta(front, body, fallback_name=skill_dir.name)
            if not meta.name:
                continue
            try:
                mtime = skill_md.stat().st_mtime
            except OSError:
                mtime = 0.0
            records.append(
                SkillRecord(
                    meta=meta,
                    source=source,
                    dir_name=skill_dir.name,
                    dir_path=skill_dir.resolve(),
                    file_path=skill_md.resolve(),
                    updated_at=_iso_from_ts(mtime),
                )
            )
        return records

    def scan(self) -> List[SkillRecord]:
        """扫描两级目录：项目技能优先，同名的内置技能被遮蔽。"""

        project_records = self._scan_dir(self._project_dir, SkillSource.PROJECT)
        builtin_records = self._scan_dir(self._builtin_dir, SkillSource.BUILTIN)
        seen: Dict[str, SkillRecord] = {}
        for rec in project_records:
            seen.setdefault(rec.meta.name, rec)
        for rec in builtin_records:
            if rec.meta.name in seen:
                continue
            seen[rec.meta.name] = rec
        return list(seen.values())

    def get(self, name: str) -> SkillRecord:
        """按技能名取记录，找不到抛 SKILL_NOT_FOUND。"""

        key = str(name or "").strip()
        for rec in self.scan():
            if rec.meta.name == key:
                return rec
        raise errors.not_found(key)

    def read_text(self, rec: SkillRecord) -> str:
        """读取 SKILL.md 全文。"""

        try:
            return rec.file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise errors.write_failed(f"读取技能文件失败：{exc}") from exc

    # ── 写入 ──

    def create(self, meta: SkillMeta, body: str) -> SkillRecord:
        """在项目技能目录下创建技能（同名已存在抛 SKILL_EXISTS）。"""

        name = str(meta.name or "").strip()
        if not name:
            raise errors.invalid_name()
        if self._project_dir.exists():
            for rec in self._scan_dir(self._project_dir, SkillSource.PROJECT):
                if rec.meta.name == name or rec.dir_name == name:
                    raise errors.exists(name)
        target_dir = self._project_dir / name
        if target_dir.exists():
            raise errors.exists(name)
        try:
            target_dir.mkdir(parents=True, exist_ok=False)
            skill_md = target_dir / "SKILL.md"
            skill_md.write_text(frontmatter.dump(meta, body), encoding="utf-8")
        except OSError as exc:
            shutil.rmtree(target_dir, ignore_errors=True)
            raise errors.write_failed(f"写入技能文件失败：{exc}") from exc
        return self.get(name)

    def delete(self, rec: SkillRecord) -> None:
        """删除技能目录（仅允许项目技能，内置技能只读）。"""

        if rec.source is not SkillSource.PROJECT:
            raise errors.builtin_readonly(rec.meta.name)
        root = self._project_dir.resolve()
        target = rec.dir_path.resolve()
        if target.parent != root or not target.exists() or not target.is_dir():
            raise errors.write_failed(f"拒绝删除目录：{target}")
        try:
            shutil.rmtree(target)
        except OSError as exc:
            raise errors.write_failed(f"删除技能失败：{exc}") from exc

    def replace_dir(self, name: str, src_tmp_dir: Path) -> SkillRecord:
        """用临时目录内容覆盖项目下的同名技能（导入覆盖场景）。"""

        safe = str(name or "").strip()
        if not safe:
            raise errors.invalid_name()
        src = Path(src_tmp_dir)
        if not src.is_dir():
            raise errors.import_failed("导入临时目录不存在")
        root = self._project_dir
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise errors.write_failed(f"创建技能目录失败：{exc}") from exc
        target = root / safe
        backup: Optional[Path] = None
        try:
            if target.exists():
                backup = root / f".{safe}.bak_{int(time.time() * 1000)}"
                target.replace(backup)
            shutil.copytree(src, target)
        except OSError as exc:
            if backup is not None and backup.exists() and not target.exists():
                try:
                    backup.replace(target)
                except OSError:
                    pass
            shutil.rmtree(target, ignore_errors=True)
            raise errors.write_failed(f"覆盖导入技能失败：{exc}") from exc
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
        return self.get(safe)
