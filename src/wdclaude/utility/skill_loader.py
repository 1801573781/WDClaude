"""Skill Loader - 渐进式加载 Skill 的三层实现 (L1/L2/L3)"""

import re
import shutil
from pathlib import Path
from typing import Dict, List, Optional


class SkillLoader:
    """Skill 加载器，支持三层渐进式加载与缓存。

    L1 - 元数据层：扫描所有 Skill 的 name + description
    L2 - 完整指令层：加载指定 Skill 的完整操作手册
    L3 - 资源层：按需读取 Skill 目录下的资源文件
    """


    def __init__(self, skill_root: Path):
        self._skill_root = Path(skill_root)
        self._metadata_cache: Optional[List[Dict[str, str]]] = None
        self._full_content_cache: Dict[str, Optional[str]] = {}


    # ========== L1: 元数据扫描 ==========


    def _scan(self) -> List[Dict[str, str]]:
        """扫描 skill/ 目录，提取每个 SKILL.md 的 frontmatter 元数据，并缓存结果。"""
        if self._metadata_cache is not None:
            return self._metadata_cache

        result: List[Dict[str, str]] = []
        if not self._skill_root.exists() or not self._skill_root.is_dir():
            self._metadata_cache = result
            return result

        for skill_dir in sorted(self._skill_root.iterdir()):
            if not skill_dir.is_dir():
                continue

            skill_md = skill_dir / "SKILL.md"
            if not skill_md.exists() or not skill_md.is_file():
                continue

            try:
                content = skill_md.read_text(encoding="utf-8")
                metadata = self._parse_frontmatter(content)
                if metadata and "name" in metadata:
                    result.append({
                        "name": metadata["name"],
                        "description": metadata.get("description") or f"Skill: {metadata['name']}",
                        "path": str(skill_dir).replace("\\", "/"),
                        "file": str(skill_md).replace("\\", "/"),
                    })
            except Exception:
                continue

        self._metadata_cache = result
        return result


    @staticmethod
    def _parse_frontmatter(content: str) -> Optional[Dict[str, str]]:
        """解析 YAML frontmatter (--- ... ---)，返回键值对字典。

        解析规则统一由 skill_center.frontmatter 提供（单一实现）。
        """
        try:
            from wdclaude.skill_center import frontmatter as _fm

            parsed, _ = _fm.parse(content)
            return parsed if parsed else None
        except Exception:  # noqa: BLE001 - 领域模块不可用时保持兼容
            match = re.match(r'^---\s*\n(.*?)\n---\s*\n', content, re.DOTALL)
            if not match:
                return None
            result: Dict[str, str] = {}
            for line in match.group(1).split('\n'):
                line = line.strip()
                if not line:
                    continue
                kv_match = re.match(r'^(\w[\w\s]*?)\s*:\s*(\S.*?)(?:\s*#.*)?$', line)
                if kv_match:
                    result[kv_match.group(1).strip()] = kv_match.group(2).strip()
            return result if result else None


    # ========== L2: 完整技能正文加载 ==========


    def _enabled_names(self) -> Optional[set]:
        """当前启用的技能名集合（由技能服务提供）；服务不可用时返回 None（不过滤）。"""
        try:
            from wdclaude.skill_center import factory as _sf

            service = _sf.get_service()
            if service is None:
                return None
            return set(service.enabled_names())
        except Exception:  # noqa: BLE001
            return None

    def load_full_skill(self, skill_name: str) -> Optional[str]:
        """L2: 加载指定 Skill 的完整 SKILL.md 内容（去掉 frontmatter），并缓存。

        失败、不存在或已被关闭时返回 None。
        """
        names = self._enabled_names()
        if names is not None and skill_name not in names:
            return None
        if skill_name in self._full_content_cache:
            return self._full_content_cache[skill_name]

        skill_md = self._skill_root / skill_name / "SKILL.md"
        if not skill_md.exists() or not skill_md.is_file():
            self._full_content_cache[skill_name] = None
            return None

        try:
            content = skill_md.read_text(encoding="utf-8")
            body = re.sub(
                r'^---\s*\n.*?\n---\s*\n', '', content, count=1, flags=re.DOTALL
            )
            body = self._resolve_placeholders(body.strip())
            self._full_content_cache[skill_name] = body
        except Exception:
            self._full_content_cache[skill_name] = None

        return self._full_content_cache[skill_name]


    @staticmethod
    def _resolve_placeholders(text: str) -> str:
        """把技能正文中的路径占位符替换为实际目录（与系统提示词同一套占位符）。

        ${project_root}      → 编码项目目录
        ${workspace}         → 工作区目录
        ${workspace_output}  → 工作区产出目录（<workspace>/.wdclaude/tmp_output）

        注入发生在每次技能激活时，因此设置里修改 workspace 后立即生效，
        无需重启或重新扫描技能。
        """
        if not text or "$" not in text:
            return text
        try:
            from wdclaude.utility.llm_api_msg import resolve_placeholders

            return resolve_placeholders(text)
        except Exception:
            return text


    # ========== L3: 脚本/模板内容按需加载 ==========


    def load_resource(self, skill_name: str, relative_path: str) -> Optional[str]:
        """L3: 读取 Skill 目录下的资源文件，返回 UTF-8 文本内容。

        文件不存在、越权访问或解码失败时返回 None。
        """
        try:
            skill_dir = (self._skill_root / skill_name).resolve()
            resource_path = (skill_dir / relative_path).resolve()
            # 安全检查：防止路径遍历攻击（Python 3.9+）
            if not resource_path.is_relative_to(skill_dir):
                return None
        except Exception:
            return None

        if not resource_path.exists() or not resource_path.is_file():
            return None

        try:
            return resource_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None


    # ========== 公开接口 & 辅助 ==========


    def get_metadata(self) -> List[Dict[str, str]]:
        """L1: 返回所有 Skill 的元数据列表 [{"name": ..., "description": ...}, ...]"""
        return self._scan()

    def invalidate_cache(self) -> None:
        """清空元数据与正文缓存，便于技能目录变更后立即重新扫描。"""
        self._metadata_cache = None
        self._full_content_cache.clear()

    def delete_skill(self, skill_name: str) -> bool:
        """删除指定技能目录（优先委托技能服务；仅允许删除项目技能）。"""
        try:
            from wdclaude.skill_center import factory as _sf

            service = _sf.get_service()
            if service is not None:
                service.delete(skill_name)
                # 通过服务 on_change 回调统一失效（若回调未注册则手动清一次）
                self.invalidate_cache()
                return True
        except Exception:  # noqa: BLE001 - 服务不可用/技能不存在时回退本地删除
            pass
        target_entry = None
        for meta in self._scan():
            if meta.get("name") == skill_name:
                target_entry = meta
                break
        if not target_entry or not target_entry.get("path"):
            return False
        root = self._skill_root.resolve()
        try:
            target = Path(target_entry["path"]).resolve()
        except Exception:
            return False
        if target.parent != root or not target.exists() or not target.is_dir():
            return False
        try:
            shutil.rmtree(target)
        except OSError:
            return False
        self.invalidate_cache()
        return True


    def list_names(self) -> List[str]:
        """L1: 返回所有 Skill 的名称列表。"""
        return [meta["name"] for meta in self._scan()]


    def format_skills_prompt(self, enabled_only: bool = True) -> str:
        """基于已扫描的元数据，生成系统提示词用的 Markdown 清单。

        无 Skill 时返回空字符串。enabled_only 时过滤掉被关闭的技能。
        """
        metadata_list = self._scan()
        if enabled_only:
            names = self._enabled_names()
            if names is not None:
                metadata_list = [m for m in metadata_list if m.get("name") in names]
        if not metadata_list:
            return ""

        lines = [
            "## Installed Skills (L1 Metadata)",
            "\n".join([
                "以下技能是可选的专业能力包，不是固定模式。请根据用户的真实输入动态判断是否加载：",
                "- 普通聊天、问答、解释、澄清，或可直接通用回答的任务：正常回复，不要加载技能。",
                "- 只有当任务明确需要某项技能的专业流程、模板或工具时，才调用 <use_skill> 加载完整指令，并按加载后的指令执行。",
                "- 技能清单只是能力提示；不要因为用户选择了页面分类、出现技能关键词或描述部分匹配就强制加载技能。",
                "- 如果技能加载失败（返回 [CRITICAL ERROR]），立即停止并说明原因，不得继续执行。",
            ]),
        ]
        for meta in metadata_list:
            lines.append(f"- **{meta['name']}**: {meta['description']}")
        lines.append("")
        lines.append("*(技能为可选能力包，仅在任务确实需要时按需加载)*")

        return "\n".join(lines)


# --- 单例 ---

_skill_loader: Optional[SkillLoader] = None


def get_skill_loader() -> SkillLoader:
    """全局获取 SkillLoader 单例，确保整个进程共用一个实例。

    v2.0（设计文档第 7 章）两级查找：B/.wdclaude/skills → 包内 wdclaude/skills。
    项目有自定义技能目录时优先，否则用包内置技能。
    """
    global _skill_loader
    if _skill_loader is None:
        from wdclaude.paths import paths

        for cand in paths.skill_dirs():
            if cand.exists() and cand.is_dir() and any(cand.iterdir()):
                _skill_loader = SkillLoader(cand)
                return _skill_loader
        # 两级均不存在有效技能：锚定 B 级目录（保持实例可构造，扫描结果为空）
        _skill_loader = SkillLoader(paths.skills_dir)
    return _skill_loader
