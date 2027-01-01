"""技能包导入器：zip 校验 → 临时目录解包 → 定位 SKILL.md → 落盘到项目技能目录。"""

from __future__ import annotations

import shutil
import uuid
import zipfile
from pathlib import Path
from typing import List

from . import errors, frontmatter, validator
from .models import SkillMeta, SkillRecord, SkillSource
from .repository import SkillRepository


class SkillImporter:
    """负责把上传的 zip 技能包导入为项目技能。"""

    def __init__(self, repo: SkillRepository, tmp_root: Path) -> None:
        self._repo = repo
        self._tmp_root = Path(tmp_root)

    def _locate_skill_dir(self, extract_dir: Path) -> Path:
        """定位技能根目录：zip 根直接含 SKILL.md，或唯一一级目录含 SKILL.md。"""

        if (extract_dir / "SKILL.md").is_file():
            return extract_dir
        children = [p for p in extract_dir.iterdir() if p.is_dir()]
        for child in children:
            if (child / "SKILL.md").is_file():
                return child
        raise errors.invalid_package("技能包内缺少 SKILL.md 文件")

    def _normalize_skill_dir(self, src: Path, target_name: str, meta: SkillMeta, body: str) -> None:
        """把解包后的技能目录整理成标准形态（重名目录改为技能名，必要时重写 SKILL.md）。"""

        if src.name == target_name:
            return
        # 目录名与技能名不同时，复制内容到新目录（由上层决定落盘方式）
        dst = src.parent / target_name
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst)
        # 确保 frontmatter 里的 name 与目录名一致
        (dst / "SKILL.md").write_text(frontmatter.dump(meta, body), encoding="utf-8")
        shutil.rmtree(src, ignore_errors=True)

    def import_zip(self, data: bytes, filename: str = "", overwrite: bool = False) -> List[SkillRecord]:
        """导入 zip 技能包，返回导入后的项目技能记录列表。"""

        members = validator.validate_zip_bytes(data)
        work = self._tmp_root / f"skill_import_{uuid.uuid4().hex[:12]}"
        try:
            work.mkdir(parents=True, exist_ok=True)
            extract_dir = work / "extract"
            extract_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(__import__("io").BytesIO(data)) as zf:
                for member in members:
                    info = zf.getinfo(member)
                    norm = member.replace("\\", "/")
                    if norm.endswith("/") or norm.startswith("__MACOSX/") or "/__MACOSX/" in norm:
                        continue
                    if norm.startswith("/") or ".." in norm.split("/"):
                        raise errors.invalid_package(f"技能包包含非法路径：{member}")
                    dest = extract_dir / norm
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out)

            skill_dir = self._locate_skill_dir(extract_dir)
            skill_md = skill_dir / "SKILL.md"
            try:
                text = skill_md.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise errors.invalid_package(f"读取 SKILL.md 失败：{exc}") from exc
            front, body = frontmatter.parse(text)
            raw_name = str(front.get("name") or skill_dir.name or "").strip()
            try:
                name = validator.validate_name(raw_name)
            except errors.SkillError as exc:
                raise errors.invalid_name(f"技能包内技能名不合法：{raw_name}") from exc
            meta = frontmatter.build_meta(front, body, fallback_name=name)
            meta = SkillMeta(
                name=name,
                description=validator.validate_description(meta.description),
                icon=validator.normalize_icon(meta.icon),
                category=validator.validate_category(meta.category),
                version=meta.version,
                tags=meta.tags,
                instruction=meta.instruction,
            )

            existing = None
            try:
                existing = self._repo.get(name)
            except errors.SkillError:
                existing = None
            if existing is not None and existing.source is SkillSource.PROJECT and not overwrite:
                raise errors.exists(name)

            # 统一目录名 = 技能名
            normalized_dir = work / f"normalized_{name}"
            shutil.copytree(skill_dir, normalized_dir)
            (normalized_dir / "SKILL.md").write_text(frontmatter.dump(meta, body), encoding="utf-8")
            record = self._repo.replace_dir(name, normalized_dir)
            return [record]
        except errors.SkillError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise errors.import_failed(f"导入技能失败：{exc}") from exc
        finally:
            shutil.rmtree(work, ignore_errors=True)
