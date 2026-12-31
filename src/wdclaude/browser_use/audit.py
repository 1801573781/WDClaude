"""Browser Use 审计写入（设计稿 7.4）。

与 computer_use.approval.AuditWriter 结构一致：每行一条 JSON，
记录 action / target(URL) / result / error_code / detail / ts。

失败不抛异常（审计不可用不得影响主流程）。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


class AuditWriter:
    """JSONL 审计写入器（追加写，目录不存在时自动创建）。"""

    def __init__(self, audit_path: Optional[Path] = None):
        self.audit_path = Path(audit_path) if audit_path else None


    def write(self, action: str, target: str = "", result: str = "ok",
              error_code: str = "", detail: str = "",
              extra: Optional[dict] = None) -> None:
        if self.audit_path is None:
            return
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            record = {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "action": action,
                "target": (target or "")[:500],
                "result": result,
                "error_code": error_code,
                "detail": (detail or "")[:500],
            }
            if extra:
                record.update(extra)
            with open(self.audit_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            # 审计失败不影响主流程
            pass


    def read_recent(self, limit: int = 20) -> list:
        """读取最近若干条审计记录（诊断用）。"""
        if self.audit_path is None or not self.audit_path.exists():
            return []
        out: list = []
        try:
            with open(self.audit_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            for line in lines[-max(1, int(limit)):]:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
        except Exception:
            return []
        return out
