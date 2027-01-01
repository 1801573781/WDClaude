"""配置加载器（v2.0 启动即项目，设计文档第 6 章）。

两级配置 + 环境变量（优先级高 → 低）：
1. 环境变量（WDCLAUDE_API_KEY → model.api_key）
2. B/.wdclaude/config/config.yaml + model_key.yaml（唯一活跃配置）
3. 包内 defaults/config.yaml（出厂默认，仅在 B 无对应文件时兜底）

密钥三级查找：env → B/.wdclaude/config/model_key.yaml → ~/.wdclaude/model_key.yaml。
记忆库单一化：base_dir 固定注入 B/.wdclaude/memory_storage/<backend>，无视 YAML 写死值。
base_path 动态层锚点（v2.0 第 6 章）：logs/backups/skill/tmp_output → B/.wdclaude/，
spec → B/spec，project_root → B。
"""
import os
from pathlib import Path
from types import SimpleNamespace

import yaml

from wdclaude.paths import paths as _paths


def _dict_to_namespace(obj):
    """递归把字典转成 SimpleNamespace，支持点号访问"""
    if isinstance(obj, dict):
        return SimpleNamespace(**{k: _dict_to_namespace(v) for k, v in obj.items()})
    elif isinstance(obj, list):
        return [_dict_to_namespace(i) for i in obj]
    return obj


def _load_yaml(path) -> dict:
    """安全读取 YAML；不存在或解析失败返回空 dict。"""
    if not path or not Path(path).exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f)
            return raw if isinstance(raw, dict) else {}
    except (OSError, yaml.YAMLError):
        return {}


def _deep_merge(base, override):
    """递归合并两个字典，override 中的值覆盖 base 的同名字段"""
    if not isinstance(base, dict) or not isinstance(override, dict):
        return override
    result = dict(base)
    for k, v in override.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def _normalize_computer_use(raw: dict) -> dict:
    """Computer Use 配置段规范化（补默认值 + 类型收敛）。

    设计稿第七章第 7 节：新增配置项必须同步改配置加载代码。
    默认 enabled=False（关闭即与现有功能完全等价）。
    """
    defaults = {
        "enabled": False,
        "helper_mode": "",
        "helper_path": "",
        "helper_args": [],
        "python_executable": "",
        "request_timeout": 20.0,
        "handshake_timeout": 30.0,
        "auto_restart": True,
        "max_level": "L1",
        "grants_file": "computer_use/grants.json",
        "audit_log": "log/computer_use/audit.jsonl",
        "audit_screenshots": False,
        "store_screenshots": False,
        "auto_confirm_destructive": False,
        "max_steps": 60,
        "max_actions_per_minute": 120,
        "tree_max_depth": 6,
        "tree_max_nodes": 200,
        "value_max_chars": 80,
        "screenshot_max_long_edge": 1280,
        "keep_image_frames": 2,
        "deny_list": [],
    }
    out = dict(defaults)
    if isinstance(raw, dict):
        for k, v in raw.items():
            out[k] = v

    # 类型收敛（非法值回退默认，避免 provider 层 AttributeError/TypeError）
    def _as_bool(key):
        val = out.get(key)
        if isinstance(val, str):
            out[key] = val.strip().lower() in ("true", "1", "yes", "on")
        else:
            out[key] = bool(val)

    def _as_int(key, minimum=None):
        try:
            out[key] = int(out.get(key))
        except (TypeError, ValueError):
            out[key] = int(defaults[key])
        if minimum is not None and out[key] < minimum:
            out[key] = minimum

    def _as_float(key, minimum=None):
        try:
            out[key] = float(out.get(key))
        except (TypeError, ValueError):
            out[key] = float(defaults[key])
        if minimum is not None and out[key] < minimum:
            out[key] = minimum

    for k in ("enabled", "auto_restart", "audit_screenshots", "store_screenshots",
              "auto_confirm_destructive"):
        _as_bool(k)
    _as_int("max_steps", 1)
    _as_int("max_actions_per_minute", 1)
    _as_int("tree_max_depth", 1)
    _as_int("tree_max_nodes", 1)
    _as_int("value_max_chars", 16)
    _as_int("screenshot_max_long_edge", 320)
    _as_int("keep_image_frames", 1)
    _as_float("request_timeout", 1.0)
    _as_float("handshake_timeout", 1.0)

    level = str(out.get("max_level") or "L1").strip().upper()
    out["max_level"] = level if level in ("L0", "L1", "L2") else "L1"

    if not isinstance(out.get("deny_list"), list):
        out["deny_list"] = []
    if not isinstance(out.get("helper_args"), list):
        out["helper_args"] = []

    for k in ("helper_mode", "helper_path", "python_executable", "grants_file", "audit_log"):
        out[k] = str(out.get(k) or "")
    return out


def _normalize_browser_use(raw: dict) -> dict:
    """Browser Use 配置段规范化（spec/browser_use_design.md 第 8 章）。

    与 computer_use 同名配置项语义与默认值保持一致；
    enabled 默认 False（关闭即与现有功能逐字等价）。
    """
    defaults = {
        "enabled": False,
        "mode": "launch",
        "cdp_port": 0,
        "cdp_host": "127.0.0.1",
        "chrome_path": "",
        "user_data_dir": "",
        "headless": False,
        "auto_launch": True,
        "attach_enabled": False,
        "request_timeout": 20.0,
        "max_steps": 300,
        "max_actions_per_minute": 300,
        "snapshot_max_nodes": 120,
        "snapshot_max_chars": 6000,
        "snapshot_name_max_chars": 60,
        "screenshot_max_long_edge": 1280,
        "allow_eval": False,
        "allow_file_url": False,
        "download_dir": "browser_use/downloads",
        "domain_allow_list": [],
        "domain_deny_list": [],
        "audit_log": "log/browser_use/audit.jsonl",
        "deny_list": [],
    }
    out = dict(defaults)
    if isinstance(raw, dict):
        for k, v in raw.items():
            out[k] = v

    def _as_bool(key):
        val = out.get(key)
        if isinstance(val, str):
            out[key] = val.strip().lower() in ("true", "1", "yes", "on")
        else:
            out[key] = bool(val)

    def _as_int(key, minimum=None):
        try:
            out[key] = int(out.get(key))
        except (TypeError, ValueError):
            out[key] = int(defaults[key])
        if minimum is not None and out[key] < minimum:
            out[key] = minimum

    def _as_float(key, minimum=None):
        try:
            out[key] = float(out.get(key))
        except (TypeError, ValueError):
            out[key] = float(defaults[key])
        if minimum is not None and out[key] < minimum:
            out[key] = minimum

    for k in ("enabled", "headless", "auto_launch", "attach_enabled",
              "allow_eval", "allow_file_url"):
        _as_bool(k)
    _as_int("cdp_port", 0)
    _as_int("max_steps", 1)
    _as_int("max_actions_per_minute", 1)
    _as_int("snapshot_max_nodes", 1)
    _as_int("snapshot_max_chars", 200)
    _as_int("snapshot_name_max_chars", 8)
    _as_int("screenshot_max_long_edge", 320)
    _as_float("request_timeout", 1.0)

    mode = str(out.get("mode") or "launch").strip().lower()
    out["mode"] = mode if mode in ("launch", "attach") else "launch"

    for k in ("domain_allow_list", "domain_deny_list", "deny_list"):
        if not isinstance(out.get(k), list):
            if isinstance(out.get(k), str) and out.get(k).strip():
                out[k] = [x.strip() for x in out.get(k).split(",") if x.strip()]
            else:
                out[k] = []

    for k in ("cdp_host", "chrome_path", "user_data_dir", "download_dir", "audit_log"):
        out[k] = str(out.get(k) or "")
    if not out["cdp_host"]:
        out["cdp_host"] = "127.0.0.1"
    return out


class _DynamicBasePath:
    """base_path 兼容层：属性值由 PathResolver 动态计算，YAML 中的 base_path 段无效。

    v2.0 锚点（设计文档第 6 章）：
    - project_root → B（启动目录）
    - spec_root → B/spec（项目资产，留 B 根）
    - skill_root / code_output_root / logs_root / backups_root → B/.wdclaude/ 下
    """

    @property
    def project_root(self) -> str:
        return str(_paths.b_root)

    @property
    def code_output_root(self) -> str:
        return str(_paths.code_output_dir)

    @property
    def logs_root(self) -> str:
        return str(_paths.logs_dir)

    @property
    def backups_root(self) -> str:
        return str(_paths.backups_dir)

    @property
    def spec_root(self) -> str:
        return str(_paths.b_spec_dir)

    @property
    def skill_root(self) -> str:
        return str(_paths.skills_dir)

    def __repr__(self) -> str:
        return f"<DynamicBasePath b_root={self.project_root} data_root={_paths.data_root}>"


def load_config(config_yaml="config.yaml", model_key_yaml="model_key.yaml"):
    """两级配置合并 + 密钥三级查找，返回点号访问命名空间。

    优先级（高 → 低）：env > B/.wdclaude/config > 包内 defaults。
    另按 memory.backend 挂载后端配置，并强制注入单一记忆库 base_dir。
    """
    # 3) 包内出厂默认
    merged = _load_yaml(_paths.pkg_defaults / config_yaml)

    # 2) B/.wdclaude/config（唯一活跃配置）
    merged = _deep_merge(merged, _load_yaml(_paths.b_model_key))
    merged = _deep_merge(merged, _load_yaml(_paths.b_config))

    # 1) 密钥三级查找之环境变量（最高优先级）
    env_key = os.environ.get("WDCLAUDE_API_KEY")
    if env_key:
        merged.setdefault("model", {})
        merged["model"]["api_key"] = env_key

    # ---------- 密钥兜底：~/.wdclaude/model_key.yaml（第三级，B 级密钥不可用时）----------
    # 兜底条件 = "B 级密钥不可用"：文件缺失，或虽存在但仍是未填写的模板
    # （首启 bootstrap 拷贝的 model_key.yaml.tpl 占位文件，无真实密钥）。
    # 判定方法：B 级文件的顶层节中不含任何真实 api_key（与模板占位一致）。
    def _b_key_usable() -> bool:
        if not _paths.b_model_key.exists():
            return False
        b_raw = _load_yaml(_paths.b_model_key)
        # 模板特征：所有 provider 节的 api_key 均为占位文本或空
        # 占位形态：'在此填写…' / 'sk-xxx…' / 纯星号 '***'（model_key.yaml.tpl 通配符）
        for v in b_raw.values():
            if isinstance(v, dict):
                key = v.get('api_key')
                if (key and '在此填写' not in str(key)
                        and not str(key).startswith('sk-xxx')
                        and str(key).strip('*')):
                    return True
        return False

    if not _b_key_usable() and _paths.home_model_key.exists():
        merged = _deep_merge(merged, _load_yaml(_paths.home_model_key))

    # ---------- 记忆后端配置（两级查找：B/.wdclaude/config/memory → 包内 defaults/memory）----------
    memory_backend = merged.get("memory", {}).get("backend") if isinstance(merged, dict) else None
    if memory_backend and memory_backend not in ("none", None):
        mem_yaml = None
        for cand_dir in _paths.memory_cfg_dirs():
            cand = cand_dir / f"{memory_backend}.yaml"
            if cand.exists():
                mem_yaml = cand
                break
        if mem_yaml is not None:
            memory_raw = _load_yaml(mem_yaml)
            if memory_raw:
                if memory_backend in memory_raw:
                    memory_config = {memory_backend: memory_raw[memory_backend]}
                else:
                    memory_config = {memory_backend: memory_raw}
                # 主配置（B 级）同名优先
                merged = _deep_merge(memory_config, merged)

    # ---------- multimodal 配置规范化（图像生命周期参数补默认值 + 类型收敛）----------
    mm_raw = merged.get("multimodal") if isinstance(merged, dict) else None
    mm = {
        "mode": "cascade",
        "image_lifetime_rounds": -1,
        "crop_image_lifetime_rounds": 8,
        "image_evict_on_context_pressure": True,
        "pressure_keep_recent_images": 2,
        "image_cache_aware": False,
    }
    if isinstance(mm_raw, dict):
        mm.update(mm_raw)
    mode_val = str(mm.get("mode") or "cascade").strip().lower()
    mm["mode"] = "native" if mode_val == "native" else "cascade"
    mm_defaults = {"image_lifetime_rounds": -1,
                   "crop_image_lifetime_rounds": 8,
                   "pressure_keep_recent_images": 2}
    for key, fallback in mm_defaults.items():
        try:
            mm[key] = int(mm.get(key))
        except (TypeError, ValueError):
            mm[key] = fallback
    if mm["pressure_keep_recent_images"] < 0:
        mm["pressure_keep_recent_images"] = 0
    for key in ("image_evict_on_context_pressure", "image_cache_aware"):
        val = mm.get(key)
        if isinstance(val, str):
            mm[key] = val.strip().lower() in ("true", "1", "yes", "on")
        else:
            mm[key] = bool(val)
    merged["multimodal"] = mm

    # ---------- video 配置规范化（spec/video_audio_spec.md 9.2）----------
    video_raw = merged.get("video") if isinstance(merged, dict) else None
    video_cfg = {
        "enabled": True,
        "extensions": [".mp4", ".mkv", ".webm", ".mov"],
        "audio_extensions": [".wav", ".mp3", ".m4a", ".flac", ".ogg", ".weba"],
        "keep_source": True,
        "max_store_mb": 2048,
        "vad_merge_gap_ms": 1200,
        "max_segment_ms": 240000,
        "max_scan_frames": 160,
        "hotwords": {"enabled": True, "max_count": 128},
        "frames": {
            "dedup_threshold": 0.98,
            "scene_threshold": 0.35,
            "change_bbox_min_area": 400,
        },
        "evidence": {
            "window_before_ms": 1500,
            "window_after_ms": 1500,
            "min_frames": 3,
        },
        "inject": {
            "max_frames_per_turn": 16,
            "frame_width": 1280,
            "frame_height": 720,
            "jpeg_quality": 80,
        },
        "analysis": {
            "enabled": True,
            "root": "",
            "max_store_mb": 2048,
            "max_tasks_per_session": 50,
            "write_readable": True,
        },
    }
    if isinstance(video_raw, dict):
        for k, v in video_raw.items():
            if k in ("hotwords", "frames", "evidence", "inject", "analysis") and isinstance(v, dict):
                nested = dict(video_cfg.get(k) or {})
                nested.update(v)
                video_cfg[k] = nested
            else:
                video_cfg[k] = v
    # 类型收敛
    for k in ("enabled", "keep_source"):
        val = video_cfg.get(k)
        if isinstance(val, str):
            video_cfg[k] = val.strip().lower() in ("true", "1", "yes", "on")
        else:
            video_cfg[k] = bool(val)
    for k, fallback in (
        ("max_store_mb", 2048), ("vad_merge_gap_ms", 1200), ("max_segment_ms", 240000),
        ("max_scan_frames", 160),
    ):
        try:
            video_cfg[k] = int(video_cfg.get(k))
        except (TypeError, ValueError):
            video_cfg[k] = fallback
    if video_cfg["vad_merge_gap_ms"] < 100:
        video_cfg["vad_merge_gap_ms"] = 100
    if video_cfg["max_segment_ms"] < 1000:
        video_cfg["max_segment_ms"] = 1000
    for key in ("extensions", "audio_extensions"):
        if not isinstance(video_cfg.get(key), list):
            video_cfg[key] = [video_cfg.get(key)] if video_cfg.get(key) else []
    # 视频分析中间文件目录（spec/video_analysis_spec.md 第 7 节）
    analysis_cfg = dict(video_cfg.get("analysis") or {})
    for key, fallback in (
        ("enabled", True),
        ("root", ""),
        ("max_store_mb", 2048),
        ("max_tasks_per_session", 50),
        ("write_readable", True),
    ):
        if key not in analysis_cfg:
            analysis_cfg[key] = fallback
    for key in ("enabled", "write_readable"):
        val = analysis_cfg.get(key)
        if isinstance(val, str):
            analysis_cfg[key] = val.strip().lower() in ("true", "1", "yes", "on")
        else:
            analysis_cfg[key] = bool(val)
    for key, fallback in (("max_store_mb", 2048), ("max_tasks_per_session", 50)):
        try:
            analysis_cfg[key] = int(analysis_cfg.get(key))
        except (TypeError, ValueError):
            analysis_cfg[key] = fallback
    if analysis_cfg["max_store_mb"] < 32:
        analysis_cfg["max_store_mb"] = 32
    if analysis_cfg["max_tasks_per_session"] < 0:
        analysis_cfg["max_tasks_per_session"] = 0
    analysis_cfg["root"] = str(analysis_cfg.get("root") or "").strip()
    video_cfg["analysis"] = analysis_cfg
    merged["video"] = video_cfg

    # ---------- Computer Use 配置规范化（spec/computer_use_design.md 第七章第 7 节）----------
    # 键必须存在且类型合法：enabled 默认 False（关闭即与现有功能完全等价），
    # 其余字段在缺省时补默认值，避免 provider 层出现 AttributeError。
    cu_raw = merged.get("computer_use") if isinstance(merged, dict) else None
    if not isinstance(cu_raw, dict):
        cu_raw = {}
    merged["computer_use"] = _normalize_computer_use(cu_raw)

    # ---------- Browser Use 配置规范化（spec/browser_use_design.md 第 8 章）----------
    bu_raw = merged.get("browser_use") if isinstance(merged, dict) else None
    if not isinstance(bu_raw, dict):
        bu_raw = {}
    merged["browser_use"] = _normalize_browser_use(bu_raw)

    # ---------- 记忆库单一化：base_dir 固定注入（v2.0 第 8 章，无视 YAML 写死值）----------
    backend_cfg = merged.get(memory_backend) if memory_backend else None
    if isinstance(backend_cfg, dict):
        storage = backend_cfg.setdefault("storage", {})
        storage["base_dir"] = str(_paths.memory_root / str(memory_backend))

    # ---------- 上下文窗口对齐主模型真实窗口（上下文超限四缺陷之 F1）----------
    # 压缩阈值与上下文压力判断的分母必须是「主模型真实窗口」：优先取
    # model_key.yaml 里主模型 provider 节点下的 context_window_tokens，
    # 缺省才回退 config.yaml 的 model_chat.context_window_tokens。
    # 否则配置写 256k、模型实际 128k 时，水位到 40% 就会撞墙，
    # 而 85% 的压缩触发线永远够不到。
    try:
        main_provider = str(((merged.get("main_model") or {}).get("provider")) or "").strip()
        provider_node = merged.get(main_provider) if main_provider else None
        real_window = 0
        if isinstance(provider_node, dict):
            real_window = int(provider_node.get("context_window_tokens") or 0)
        if real_window > 0:
            merged.setdefault("model_chat", {})["context_window_tokens"] = real_window
            merged.setdefault("context_compression", {})["max_context_length"] = real_window
        # 压缩配置补默认值（新增 keep_recent_messages 后必须同步规范化，
        # 否则旧配置文件缺项时压缩器只能靠 getattr 兜底，语义不可见）
        comp = merged.setdefault("context_compression", {})
        comp.setdefault("keep_recent_messages", 6)
    except (TypeError, ValueError, AttributeError):
        pass

    # ---------- base_path 动态化 ----------
    merged["base_path"] = _DynamicBasePath()

    return _dict_to_namespace(merged)


# 全局单例：首次 import 加载一次，之后所有模块共享（sys.modules 缓存机制）
global_cfg = load_config()
