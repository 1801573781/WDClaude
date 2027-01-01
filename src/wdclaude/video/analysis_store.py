"""视频分析中间文件目录管理（spec/video_analysis_spec.md 第 3~5 章）。

目录布局：
    <工作区>/video_analysis/
      <conversation_id>/
        session.json
        0001_<视频名>/
          meta.json / timeline.json / evidence.json / evidence.md / events.json
          audio/ (audio_16k.wav / vad.json / transcript.json / hotwords.json / segments/)
          frames/ (f_<ms>.jpg / c_<ms>.jpg)
      index.json                # 原视频路径 -> 任务目录（供工具查找）
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "analysis_cfg",
    "analysis_root",
    "create_task_dir",
    "find_task_dir",
    "write_meta",
    "write_json",
    "write_text_file",
    "mark_active",
    "unmark_active",
    "cleanup_quota",
    "list_sessions",
    "task_dir_of",
    "delete_task",
    "sanitize_name",
    "safe_conversation_id",
]

_LOCK = threading.RLock()
_ACTIVE: set = set()          # 正在处理中的任务目录（规范化路径）
_SEQ_RE = re.compile(r"^(\d{4})_")
_BAD_NAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _cfg(obj, key: str, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _norm(path: Any) -> str:
    return str(Path(str(path)).resolve()).replace("\\", "/").casefold() if path else ""


# ---------- 配置 ----------


def analysis_cfg(global_cfg=None) -> Dict[str, Any]:
    """读取 video.analysis 配置（缺省补默认值）。"""

    cfg = global_cfg
    if cfg is None:
        try:
            from wdclaude.utility.config_loader import global_cfg as _g

            cfg = _g
        except Exception:  # noqa: BLE001
            cfg = None
    out: Dict[str, Any] = {
        "enabled": True,
        "root": "",
        "max_store_mb": 2048,
        "max_tasks_per_session": 50,
        "write_readable": True,
    }
    raw = _cfg(_cfg(cfg, "video", None), "analysis", None)
    if raw is not None:
        for key in list(out):
            val = _cfg(raw, key, None)
            if val is not None:
                out[key] = val
    for key in ("enabled", "write_readable"):
        val = out.get(key)
        if isinstance(val, str):
            out[key] = val.strip().lower() in ("true", "1", "yes", "on")
        else:
            out[key] = bool(val)
    for key, fallback in (("max_store_mb", 2048), ("max_tasks_per_session", 50)):
        try:
            out[key] = int(out.get(key))
        except (TypeError, ValueError):
            out[key] = fallback
    if out["max_store_mb"] < 32:
        out["max_store_mb"] = 32
    if out["max_tasks_per_session"] < 0:
        out["max_tasks_per_session"] = 0
    out["root"] = str(out.get("root") or "").strip()
    return out


def analysis_root(global_cfg=None) -> Path:
    """总目录：配置 root；否则 <工作区>/video_analysis；
    未单独设置工作区时回退 <编码项目>/.wdclaude/video_analysis。"""

    cfg = analysis_cfg(global_cfg)
    root_text = str(cfg.get("root") or "").strip()
    if root_text:
        root = Path(root_text).expanduser()
    else:
        try:
            from wdclaude import paths as paths_mod
            from wdclaude.paths import paths as _paths

            runtime = getattr(paths_mod, "_RUNTIME", None)
            if getattr(runtime, "workspace", ""):
                root = _paths.workspace / "video_analysis"
            else:
                root = _paths.b_root / ".wdclaude" / "video_analysis"
        except Exception:  # noqa: BLE001
            root = Path.cwd() / "video_analysis"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------- 命名 ----------


def sanitize_name(name: Any, max_len: int = 60) -> str:
    """去掉 Windows 非法文件名字符，空白压成下划线，截断到 max_len。"""

    text = _BAD_NAME_RE.sub("_", str(name or "").strip())
    text = re.sub(r"\s+", "_", text)
    text = text.strip("._ ")
    if not text:
        text = "video"
    return text[:max_len]


def safe_conversation_id(conversation_id: Any) -> str:
    text = str(conversation_id or "").strip()
    if not text:
        text = "cli_default"
    text = re.sub(r"[^A-Za-z0-9_\-]", "_", text)
    return text[:96] or "cli_default"


# ---------- JSON 读写 ----------


def write_json(path: Path, data: Any) -> None:
    """原子写 JSON（UTF-8、中文不转义）。"""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("写入 %s 失败: %s", path, exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def write_text_file(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(str(text or ""), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入 %s 失败: %s", path, exc)


def _read_json(path: Path) -> Optional[Any]:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return None


def write_meta(task_dir: str | Path, updates: Dict[str, Any]) -> Dict[str, Any]:
    """合并写入 meta.json（不存在时新建）。"""

    path = Path(str(task_dir)) / "meta.json"
    with _LOCK:
        data = _read_json(path)
        if not isinstance(data, dict):
            data = {}
        data.update(updates or {})
        data["updated_at"] = _now_iso()
        write_json(path, data)
    return data


# ---------- 会话 / 任务登记 ----------


def _write_session(conv_dir: Path, cid: str, title: str = "") -> None:
    path = conv_dir / "session.json"
    data = _read_json(path)
    if not isinstance(data, dict):
        data = {"id": cid, "title": title or "", "created_at": _now_iso()}
    if title:
        data["title"] = title
    data.setdefault("id", cid)
    data.setdefault("title", "")
    data["updated_at"] = _now_iso()
    write_json(path, data)


def _index_path(root: Path) -> Path:
    return Path(root) / "index.json"


def register_task(task_dir: str | Path, source_path: str | Path, root: Optional[Path] = None) -> None:
    """在 index.json 记录「原视频路径 → 任务目录相对路径」（同一视频取最新任务）。"""

    try:
        task = Path(str(task_dir)).resolve()
        base = Path(root).resolve() if root else task.parent.parent
        key = _norm(source_path)
        if not key:
            return
        rel = task.relative_to(base).as_posix()
        idx_path = _index_path(base)
        with _LOCK:
            data = _read_json(idx_path)
            if not isinstance(data, dict):
                data = {}
            tasks = data.get("tasks")
            if not isinstance(tasks, dict):
                tasks = {}
            tasks[key] = rel
            data = {"version": 1, "updated_at": _now_iso(), "tasks": tasks}
            write_json(idx_path, data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("登记视频任务索引失败: %s", exc)


def find_task_dir(source_path: str | Path, global_cfg=None) -> Optional[Path]:
    """按原视频路径查找最新任务目录（先查 index.json，再扫描 meta.json）。"""

    key = _norm(source_path)
    if not key:
        return None
    root = analysis_root(global_cfg)
    data = _read_json(_index_path(root))
    if isinstance(data, dict):
        tasks = data.get("tasks")
        if isinstance(tasks, dict):
            rel = tasks.get(key)
            if rel:
                cand = (root / str(rel)).resolve()
                try:
                    cand.relative_to(root.resolve())
                except ValueError:
                    cand = None
                if cand is not None and cand.is_dir():
                    return cand
    # 兜底：扫描各会话任务目录的 meta.json，取最近修改的一个
    best: Optional[Path] = None
    best_mtime = -1.0
    try:
        for meta_path in root.glob("*/*/meta.json"):
            meta = _read_json(meta_path)
            if not isinstance(meta, dict):
                continue
            src = meta.get("source")
            src_path = src.get("path") if isinstance(src, dict) else src
            if _norm(src_path or "") != key:
                continue
            mtime = meta_path.stat().st_mtime
            if mtime > best_mtime:
                best_mtime = mtime
                best = meta_path.parent
    except OSError:
        pass
    return best


def create_task_dir(
    conversation_id: str,
    source_path: str | Path,
    *,
    session_title: str = "",
    global_cfg=None,
) -> Path:
    """为一次视频任务分配目录：<root>/<会话>/<四位序号>_<视频名>/ 及子目录。"""

    root = analysis_root(global_cfg)
    cid = safe_conversation_id(conversation_id)
    src = Path(str(source_path))
    stem = sanitize_name(src.stem)
    with _LOCK:
        conv_dir = root / cid
        conv_dir.mkdir(parents=True, exist_ok=True)
        seq = 1
        try:
            for child in conv_dir.iterdir():
                m = _SEQ_RE.match(child.name)
                if m and child.is_dir():
                    seq = max(seq, int(m.group(1)) + 1)
        except OSError:
            pass
        task_dir: Optional[Path] = None
        for _ in range(1000):
            cand = conv_dir / f"{seq:04d}_{stem}"
            try:
                cand.mkdir(parents=False, exist_ok=False)
                task_dir = cand
                break
            except FileExistsError:
                seq += 1
        if task_dir is None:
            task_dir = conv_dir / f"{seq:04d}_{stem}_{int(time.time())}"
            task_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("audio", "audio/segments", "frames"):
            (task_dir / sub).mkdir(parents=True, exist_ok=True)
        _write_session(conv_dir, cid, session_title)
        register_task(task_dir, src, root)
    mark_active(task_dir)
    return task_dir


def mark_active(task_dir: str | Path) -> None:
    with _LOCK:
        _ACTIVE.add(_norm(task_dir))


def unmark_active(task_dir: str | Path) -> None:
    with _LOCK:
        _ACTIVE.discard(_norm(task_dir))


def is_active(task_dir: str | Path) -> bool:
    with _LOCK:
        return _norm(task_dir) in _ACTIVE


# ---------- 配额与按会话保留 ----------


def _dir_size(path: Path) -> int:
    total = 0
    try:
        for f in path.rglob("*"):
            if f.is_file():
                try:
                    total += f.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def cleanup_quota(global_cfg=None) -> int:
    """按 max_store_mb / max_tasks_per_session 清理最旧的已完成任务目录。

    正在处理中的任务（_ACTIVE）不清理。返回释放的字节数。
    """

    cfg = analysis_cfg(global_cfg)
    root = analysis_root(global_cfg)
    freed = 0

    def _task_dirs() -> List[Path]:
        out: List[Path] = []
        try:
            for conv in root.iterdir():
                if not conv.is_dir():
                    continue
                for child in conv.iterdir():
                    if child.is_dir() and _SEQ_RE.match(child.name):
                        out.append(child)
        except OSError:
            pass
        return out

    with _LOCK:
        # 1) 单会话任务数上限：保留最新的 N 个
        limit = int(cfg.get("max_tasks_per_session") or 0)
        if limit > 0:
            for conv in root.iterdir() if root.exists() else []:
                if not conv.is_dir():
                    continue
                tasks = sorted(
                    [c for c in conv.iterdir() if c.is_dir() and _SEQ_RE.match(c.name)],
                    key=lambda p: p.name,
                )
                if len(tasks) <= limit:
                    continue
                for old in tasks[: len(tasks) - limit]:
                    if is_active(old):
                        continue
                    freed += _dir_size(old)
                    shutil.rmtree(old, ignore_errors=True)

        # 2) 总配额
        max_bytes = int(cfg.get("max_store_mb") or 2048) * 1024 * 1024
        entries = []
        total = 0
        for d in _task_dirs():
            size = _dir_size(d)
            total += size
            try:
                mtime = d.stat().st_mtime
            except OSError:
                mtime = 0.0
            entries.append((d, size, mtime))
        if total <= max_bytes:
            return freed
        entries.sort(key=lambda t: t[2])
        for d, size, _ in entries:
            if total - freed <= max_bytes:
                break
            if is_active(d):
                continue
            shutil.rmtree(d, ignore_errors=True)
            freed += size
    return freed


# ---------- 查询 ----------


def task_dir_of(conversation_id: str, task: str, global_cfg=None) -> Optional[Path]:
    """按会话与任务目录名定位合法的任务目录（防路径穿越）。"""

    cid = safe_conversation_id(conversation_id)
    name = str(task or "").strip()
    if not name or name != Path(name).name or name in (".", ".."):
        return None
    root = analysis_root(global_cfg)
    cand = (root / cid / name).resolve()
    try:
        cand.relative_to((root / cid).resolve())
    except ValueError:
        return None
    return cand if cand.is_dir() else None


def delete_task(conversation_id: str, task: str, global_cfg=None) -> bool:
    """删除某任务的中间文件目录（处理中的任务拒绝删除），并清理索引记录。"""

    target = task_dir_of(conversation_id, task, global_cfg)
    if target is None:
        return False
    if is_active(target):
        return False
    root = analysis_root(global_cfg)
    with _LOCK:
        shutil.rmtree(target, ignore_errors=True)
        try:
            rel = target.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            rel = ""
        if rel:
            idx_path = _index_path(root)
            data = _read_json(idx_path)
            if isinstance(data, dict) and isinstance(data.get("tasks"), dict):
                tasks_map = data["tasks"]
                stale = [k for k, v in tasks_map.items() if str(v) == rel]
                if stale:
                    for k in stale:
                        tasks_map.pop(k, None)
                    data["updated_at"] = _now_iso()
                    write_json(idx_path, data)
    return not target.exists()


def _task_summary(task_dir: Path) -> Dict[str, Any]:
    meta = _read_json(task_dir / "meta.json")
    meta = meta if isinstance(meta, dict) else {}
    source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
    counts = meta.get("counts") if isinstance(meta.get("counts"), dict) else {}
    try:
        mtime = task_dir.stat().st_mtime
    except OSError:
        mtime = 0.0
    seq_text = task_dir.name.split("_", 1)[0]
    try:
        seq = int(seq_text)
    except ValueError:
        seq = 0
    summary = ""
    if counts:
        media_kind = str(meta.get("media_kind") or "video")
        if media_kind == "audio":
            summary = f"{int(counts.get('utterances', 0) or 0)} 句语音，音频"
        else:
            summary = (
                f"{int(counts.get('utterances', 0) or 0)} 句语音，"
                f"{int(counts.get('frames', 0) or 0)} 个关键帧，"
                f"{int(counts.get('events', 0) or 0)} 个变化事件"
            )
    return {
        "task": task_dir.name,
        "seq": seq,
        "path": str(task_dir).replace("\\", "/"),
        "video": str(source.get("name") or meta.get("video") or ""),
        "source_path": str(source.get("path") or ""),
        "status": str(meta.get("status") or "unknown"),
        "asr_error": str(meta.get("asr_error") or ""),
        "error": str(meta.get("error") or ""),
        "summary": summary,
        "started_at": str(meta.get("started_at") or ""),
        "finished_at": str(meta.get("finished_at") or ""),
        "mtime": mtime,
        "media_kind": str(meta.get("media_kind") or "video"),
        "has_audio": bool(meta.get("has_audio", False)),
        "counts": counts,
    }


def _conversation_title(cid: str) -> str:
    """会话标题兜底：来自 WebUI 对话记录（session.json 未写标题时使用）。"""

    try:
        from wdclaude.webui.storage.conversation_store import ConversationStore

        record = ConversationStore().get(cid)
        if isinstance(record, dict):
            return str(record.get("title") or "")
    except Exception:  # noqa: BLE001
        pass
    return ""


def list_sessions(global_cfg=None) -> List[Dict[str, Any]]:
    """列出所有会话及其视频任务摘要（按最近更新倒序）。"""

    root = analysis_root(global_cfg)
    sessions: List[Dict[str, Any]] = []
    try:
        conv_dirs = [c for c in root.iterdir() if c.is_dir()]
    except OSError:
        return sessions
    for conv in conv_dirs:
        sess = _read_json(conv / "session.json")
        sess = sess if isinstance(sess, dict) else {}
        tasks: List[Dict[str, Any]] = []
        try:
            for child in conv.iterdir():
                if child.is_dir() and _SEQ_RE.match(child.name):
                    tasks.append(_task_summary(child))
        except OSError:
            pass
        tasks.sort(key=lambda t: t.get("seq") or 0, reverse=True)
        updated = str(sess.get("updated_at") or "")
        if not updated and tasks:
            updated = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(max(t.get("mtime") or 0 for t in tasks)))
        title = str(sess.get("title") or "")
        if not title:
            title = _conversation_title(conv.name)
        sessions.append(
            {
                "id": conv.name,
                "title": title,
                "updated_at": updated,
                "tasks": tasks,
            }
        )
    sessions.sort(key=lambda s: str(s.get("updated_at") or ""), reverse=True)
    return sessions
