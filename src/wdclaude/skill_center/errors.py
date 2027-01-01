"""技能中心领域异常（带错误码与建议 HTTP 状态码）。"""

from __future__ import annotations


class SkillError(Exception):
    """技能领域统一异常。

    code    : 机器可读错误码（前端按需匹配）
    message : 面向用户的中文提示
    status  : Web 层建议返回的 HTTP 状态码
    """

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = str(code or "SKILL_ERROR")
        self.message = str(message or "技能操作失败")
        self.status = int(status or 400)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "status": self.status}


# ── 常用错误构造（统一文案，避免各处各写一份）──


def not_found(name: str) -> SkillError:
    return SkillError("SKILL_NOT_FOUND", f"技能不存在：{name}", 404)


def exists(name: str) -> SkillError:
    return SkillError("SKILL_EXISTS", f"技能已存在：{name}", 409)


def builtin_readonly(name: str) -> SkillError:
    return SkillError("BUILTIN_READONLY", f"内置技能不可修改或删除：{name}", 403)


def invalid_name(message: str = "技能名不合法：仅允许小写字母、数字、下划线和短横线，最长 64 位") -> SkillError:
    return SkillError("INVALID_NAME", message, 400)


def invalid_fields(message: str) -> SkillError:
    return SkillError("INVALID_FIELDS", message, 400)


def invalid_package(message: str) -> SkillError:
    return SkillError("INVALID_PACKAGE", message, 400)


def package_too_large(message: str) -> SkillError:
    return SkillError("PACKAGE_TOO_LARGE", message, 413)


def write_failed(message: str) -> SkillError:
    return SkillError("WRITE_FAILED", message, 500)


def import_failed(message: str) -> SkillError:
    return SkillError("IMPORT_FAILED", message, 400)
