"""Session 内上下文压缩器（独立组件）。

对应设计文档第五章。

ContextCompressor 不继承 MemoryInterface，作为独立组件存在。
query_loop.py 直接持有 ContextCompressor 引用，不通过 Memory 接口调用。

职责：
- Token 水位监控（优先使用 API 返回的 prompt_tokens，降级为本地估算）
- 三段上下文结构压缩（固定区不动 / 摘要区 / 滚动区）
- 工具结果截断（file_view 截断、bash 截断、create/str_replace 保留）
- 恢复期管理（压缩后 2-3 轮内不再压缩，但支持轻量压缩和强制压缩）
- 结束检测（检测到用户可能结束时不压缩）
"""

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_PROMPT_DIR = Path(__file__).parent / "prompts"


def _load_prompt(filename: str) -> str:
    """加载 Prompt 模板文件。"""
    try:
        return (_PROMPT_DIR / filename).read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.warning(f"Prompt 模板未找到: {filename}")
        return ""


def _estimate_tokens(text: str) -> int:
    """估算 token 数（CJK 字符按 1 字符 ≈ 1 token，其余按 3.5 字符 ≈ 1 token）。

    旧实现统一按 len/2.5 折算：中文密集文本（1 字 ≈ 1 token）会被低估约
    2.5 倍，水位判定随之偏低 → 压缩迟迟不触发 → 直接撞模型窗口硬上限。
    """
    if not text:
        return 0
    s = str(text)
    cjk = 0
    for ch in s:
        o = ord(ch)
        if (0x4E00 <= o <= 0x9FFF) or (0x3000 <= o <= 0x303F) or (0xFF00 <= o <= 0xFFEF):
            cjk += 1
    other = len(s) - cjk
    # 0.75 token/汉字：接近主流中文分词器实测（1 token ≈ 1.3 汉字）。
    # 取值略偏保守：宁早触发压缩，也不要漏判后撞模型硬上限。
    return int(cjk * 0.75 + other / 3.5)


def _estimate_messages_tokens(messages: List[Dict]) -> int:
    """估算 api_messages 列表的总 token 数。"""
    total = 0
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, str):
            total += _estimate_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    # 图像段按固定额度估算（与 query_loop 的压力估算保持一致）
                    if part.get("type") in ("image_url", "input_image"):
                        total += 1100
                    else:
                        total += _estimate_tokens(str(part.get("text", "")))
        # role 标签的固定开销
        total += 4
    return total


def effective_context_window(config: Any) -> int:
    """返回主模型真实的上下文窗口（输入+输出合计），全项目唯一口径。

    三处配置都可能声明窗口，取其中的最小值作为硬上限（宁可保守，绝不放大）：
      1) model_key.yaml 里 main_model.provider 指向的 provider 节点的
         context_window_tokens —— 模型自身的硬上限，最可信；
      2) config.yaml 的 model_chat.context_window_tokens；
      3) config.yaml 的 context_compression.max_context_length（可以配得更保守）。

    为什么必须取 min：曾出现 config.yaml 写 256000、而模型实际只有 128000 的
    漂移。压缩器按 256000 算水位，屏幕显示 49%（124k）其实是真实的 98%，
    effective_tokens 永远到不了 85% 的阈值 → 压缩迟迟不触发 → 下一轮请求
    直接撞模型硬上限报 context length，被强制熔断。分母必须是真实窗口。
    """
    candidates: List[int] = []
    try:
        main_model = getattr(config, "main_model", None)
        provider_name = getattr(main_model, "provider", None) if main_model else None
        if provider_name:
            provider_cfg = getattr(config, str(provider_name), None)
            if provider_cfg is not None:
                win = int(getattr(provider_cfg, "context_window_tokens", 0) or 0)
                if win > 0:
                    candidates.append(win)
    except Exception:  # noqa: BLE001
        pass
    for section, key in (("model_chat", "context_window_tokens"),
                         ("context_compression", "max_context_length")):
        try:
            sec = getattr(config, section, None)
            win = int(getattr(sec, key, 0) or 0) if sec is not None else 0
            if win > 0:
                candidates.append(win)
        except Exception:  # noqa: BLE001
            pass
    return min(candidates) if candidates else 128000


# 本项目的工具结果消息格式（tool_executor.execute_code_tool 产出）：
#   {"role": "system", "content": "[file_view] 工具执行结果：..."}
_TOOL_RESULT_HEAD_RE = re.compile(r"^\[[A-Za-z_][\w-]*\]\s*工具执行结果")


def _is_tool_result(msg: Any) -> bool:
    """判断一条消息是否为工具执行结果（按真实格式判定）。

    旧实现只认 "[TOOL_RESULT]" / "[BLOCKED]" 字样，而本项目从未产出过
    "[TOOL_RESULT]" 标记 → 截断逻辑与结束检测的信号全部永远落空。
    """
    if not isinstance(msg, dict):
        return False
    content = msg.get("content", "")
    if not isinstance(content, str):
        return False
    head = content[:80]
    if _TOOL_RESULT_HEAD_RE.match(head):
        return True
    return ("[BLOCKED]" in head) or ("[ERROR" in head) or ("[CRITICAL ERROR]" in head)


class ContextCompressor:
    """Session 内上下文压缩器。

    独立于 Memory 接口，由 query_loop.py 直接持有。

    操作对象是 Session 内的 api_messages（对话历史），
    与跨 Session 的 Layer 0/1/2 记忆系统是正交关注点。
    """

    # 结束检测关键词
    _END_KEYWORDS = {"好的", "谢谢", "就这样", "可以了", "没了", "明白", "了解"}

    # 技术关键词（用于判断是否真正结束）
    _TECH_KEYWORDS = {
        "py", "python", "bug", "error", "配置", "config", "架构", "数据库",
        "api", "工具", "路径", "文件", "代码", "函数", "类", "模块",
        "测试", "test", "部署", "创建", "修改", "删除", "运行", "执行",
    }

    def __init__(self, config: Any):
        """初始化上下文压缩器。

        Args:
            config: 全局配置对象
        """
        self._config = config
        self._recovery_counter = 0  # 恢复期计数
        # 运行时下调的有效窗口覆盖值（API 已报超长时按比例收缩），0 表示用配置口径
        self._window_override = 0
        self._llm_chat_fn = None
        self._last_compression_stats: Optional[Dict] = None
        # 最近一次压缩的新旧消息下标映射：index_map[新下标] = 旧下标，-1 = 新生成的摘要消息。
        # 压缩重排了消息列表，图像生命周期的 msg_index 锚点必须据此重排，否则降级会替换错位置。
        self._last_index_map: List[int] = []

        # 从 config/context_compression.yaml 或全局配置加载
        self._compress_config = self._load_compress_config(config)

    def _load_compress_config(self, config: Any) -> Any:
        """加载上下文压缩配置。"""
        from types import SimpleNamespace

        # 尝试从全局配置读取
        if hasattr(config, "context_compression"):
            return config.context_compression

        # 尝试从独立 YAML 加载（历史代码残留 MyClaude 路径，实际项目为 WDClaude）
        config_path = Path("D:/AI/WDClaude/.wdclaude/config/context_compression.yaml")
        if config_path.exists():
            try:
                import yaml

                with open(config_path, "r", encoding="utf-8") as f:
                    yaml_data = yaml.safe_load(f)
                    if yaml_data and "context_compression" in yaml_data:
                        return _dict_to_namespace(yaml_data["context_compression"])
            except Exception as e:
                logger.warning(f"加载 context_compression.yaml 失败: {e}")

        # 默认配置
        return SimpleNamespace(
            enabled=True,
            max_context_length=128000,
            compress_threshold=0.85,
            warning_threshold=0.70,
            target_ratio=0.40,
            keep_recent_turns=3,
            recovery_turns=3,
            summary_max_tokens=2048,
            summary_temperature=0.1,
            summary_timeout=120,
            tool_result_truncate_lines=20,
            file_view_large_threshold=50,
            fallback_token_estimation=True,
        )

    def _context_window(self) -> int:
        """返回压缩水位使用的分母（模型真实上下文窗口，见 effective_context_window）。"""
        try:
            local = int(getattr(self._compress_config, "max_context_length", 0) or 0)
        except Exception:  # noqa: BLE001
            local = 0
        window = int(effective_context_window(self._config) or 0)
        if window <= 0:
            return local or 128000
        if local > 0:
            # 本地配置只能更保守（更小），不得把分母放大到模型硬上限之上
            window = min(local, window)
        override = int(getattr(self, "_window_override", 0) or 0)
        if override > 0:
            # API 已实际报超长 → 说明配置口径偏大，按运行时下调值当分母
            window = min(window, override)
        return window


    def shrink_window(self, factor: float = 0.85) -> int:
        """API 报超长后下调有效窗口（运行时纠偏），返回新的窗口值。

        配置里的窗口可能大于服务端实际上限（provider 节点缺失、模型改名等）。
        与其反复拿同样偏大的分母去撞 400，不如按实测把分母收缩一档。
        """
        cur = self._context_window()
        new_val = max(16000, int(cur * float(factor or 0.85)))
        self._window_override = new_val
        return new_val


    def _output_reserve(self, max_context: int) -> int:
        """本轮还要预留给模型输出的 token 额度（与 prompt 抢同一个窗口）。"""
        try:
            init_max = int(getattr(self._config.model_chat, "initial_max_tokens", 0) or 0)
        except Exception:  # noqa: BLE001
            return 0
        if init_max <= 0 or max_context <= 0:
            return 0
        # 上限取窗口的 10%：chat_with_retry 已会按「窗口 - prompt」自动收窄输出预算
        return min(init_max, int(max_context * 0.1))


    def _water_ratio(self, tokens: int, max_context: int, reserve: int) -> float:
        """含输出预留的水位。

        只拿「估算 tokens / 窗口」判阈值会被骗过：轻量压缩后估算 81%（< 85%）
        被判定为「压够了」，可再加上还要预留的输出额度，实际水位 91%，请求
        照样被 API 判超长 400。水位判定必须与首次判定同口径（含预留）。
        """
        if max_context <= 0:
            return 0.0
        return (float(tokens or 0) + float(reserve or 0)) / float(max_context)


    def set_llm_chat_fn(self, fn):
        """注入 LLM 调用函数（用于生成摘要）。"""
        self._llm_chat_fn = fn

    def compress(
        self,
        api_messages: list,
        prompt_tokens: int,
        initial_msg_count: int,
        force: bool = False,
    ) -> Tuple[list, Optional[Dict]]:
        """压缩 Session 内上下文。

        对应设计文档第五章 5.4-5.5 节。

        Args:
            api_messages: 当前 api_messages 列表
            prompt_tokens: 上一轮 API 返回的 prompt_tokens（0 表示无）
            initial_msg_count: 固定区消息数量（不参与压缩）

        Returns:
            (new_api_messages, compression_stats)
            compression_stats 为 None 表示未执行压缩
        """
        if not self._compress_config.enabled:
            return api_messages, None

        # 计算 token 水位
        # 分母必须是「模型真实窗口」（provider 节点 / model_chat / 本地配置取最小值）。
        # 旧实现直接读 context_compression.max_context_length（256000），而模型
        # 真实窗口只有 128000 → 水位显示 49% 实际已是 98%：阈值永远不触发，
        # 下一次请求直接撞模型硬上限被判超长熔断。
        max_context = self._context_window()
        if prompt_tokens and prompt_tokens > 0:
            current_tokens = prompt_tokens
        elif getattr(self._compress_config, "fallback_token_estimation", True):
            current_tokens = _estimate_messages_tokens(api_messages)
        else:
            return api_messages, None

        threshold = float(getattr(self._compress_config, "compress_threshold", 0.85))
        reserve = self._output_reserve(max_context)
        ratio = self._water_ratio(current_tokens, max_context, reserve)

        # 低于阈值，不压缩（force=True 时跳过阈值，供 API 已报超长错误后强压）
        if not force and ratio < threshold:
            return api_messages, None

        # 结束检测：如果用户可能结束，跳过压缩。
        # 但只在「水位还没真正危险」时才允许跳过：12:16 现场就是水位已 114%、
        # 结束检测误判（last_user 是文件名、连续短输入等）把压缩整体跳过 →
        # 上下文原样再发一次必然 400。真正快满窗口时压缩优先于结束检测。
        if not force and ratio < 0.95 and self._is_likely_ending(api_messages):
            logger.info("检测到用户可能结束对话，跳过压缩")
            return api_messages, None

        # 首轮对话不压缩（force=True 时不设限：API 已实报超长，条数再少也得压）
        scrollable = api_messages[initial_msg_count:]
        if not force and len(scrollable) < 4:
            logger.info("对话轮次过少，不压缩")
            return api_messages, None

        # 恢复期处理：force=True 表示 API 已经报「超长 400」，此时任何轻量压缩
        # 都不够用（实测 114% → 81% 仍然 400），必须直接做完整压缩。
        # 旧实现忽略了 force，恢复期内强行只做 light → 压缩无效果 → 直接熔断。
        recovery_turns = int(getattr(self._compress_config, "recovery_turns", 3))
        if self._recovery_counter > 0 and not force:
            self._recovery_counter -= 1
            if ratio < 0.95:
                logger.info(f"恢复期内（剩余 {self._recovery_counter} 轮），尝试轻量压缩")
                new_messages, stats = self._light_compress(
                    api_messages, initial_msg_count, current_tokens, max_context
                )
                if stats:
                    # 轻量压缩后水位仍压不下来（含输出预留口径），立刻升级为完整压缩。
                    # 12:16 现场：估算 81% < 85% 被判定为够，但 +10% 输出预留后是 91%，
                    # 送出去照样 400，然后重试路径又无路可走被判死。
                    after_ratio = self._water_ratio(
                        int(stats.get("tokens_after", 0) or 0), max_context, reserve
                    )
                    if after_ratio < threshold:
                        return new_messages, stats
                    logger.warning(
                        f"轻量压缩后水位（含输出预留）仍为 {after_ratio:.0%}"
                        f"（≥ {threshold:.0%}），升级为完整压缩"
                    )
                    api_messages = new_messages
                    current_tokens = int(stats.get("tokens_after", current_tokens))
                    ratio = self._water_ratio(current_tokens, max_context, reserve)
                else:
                    # 没有可截断的工具结果 → 轻量压缩等于没做，必须走完整压缩，
                    # 否则恢复期内会一直拿超阈值的上下文去请求（12:16 现场）。
                    logger.warning("轻量压缩无效果（无大工具结果），升级为完整压缩")
            else:
                # 恢复期内 ≥ 95%（含输出预留）：强制完整压缩
                logger.warning("恢复期内 token ≥ 95%，强制完整压缩")

        # 执行完整压缩
        new_messages, stats = self._full_compress(
            api_messages, initial_msg_count, current_tokens, max_context
        )

        # 完整压缩后水位仍不达标（或压根没压动）：说明「保留最近 N 轮」本身就塞满
        # 了超大工具结果 / 图像段，必须继续加压（激进压缩）。
        if stats:
            after_full = self._water_ratio(
                int(stats.get("tokens_after", 0) or 0), max_context, reserve
            )
        else:
            after_full = threshold
        if after_full >= threshold:
            aggr_msgs, aggr_stats = self._aggressive_compress(
                api_messages, initial_msg_count, max_context, reserve, threshold
            )
            if aggr_stats and (
                not stats or aggr_stats.get("tokens_after", 0) < stats.get("tokens_after", 0)
            ):
                new_messages, stats = aggr_msgs, aggr_stats

        if stats:
            self._recovery_counter = recovery_turns
            self._last_compression_stats = stats
            # 对外展示也要用与判定同口径的水位（含输出预留），否则用户看到
            # 「81%」却被判超限，会以为压缩没起作用（12:16 现场的真实困惑）。
            try:
                stats["ratio_after_with_reserve"] = self._water_ratio(
                    int(stats.get("tokens_after", 0) or 0), max_context, reserve
                )
                stats["ratio_before_with_reserve"] = self._water_ratio(
                    int(stats.get("tokens_before", 0) or 0), max_context, reserve
                )
            except Exception:  # noqa: BLE001
                pass

        return new_messages, stats

    def _full_compress(
        self,
        api_messages: list,
        initial_msg_count: int,
        current_tokens: int,
        max_context: int,
    ) -> Tuple[list, Optional[Dict]]:
        """执行完整压缩（含 LLM 摘要）。

        流程：
        1. 确定压缩范围（保留最近 N 轮原文）
        2. 提取关键信息（调用 LLM）
        3. 合并到现有摘要
        4. 重构 api_messages
        5. 截断历史工具结果
        """
        keep_recent = int(getattr(self._compress_config, "keep_recent_turns", 3))

        # 分割固定区和可压缩区
        fixed_messages = api_messages[:initial_msg_count]
        scrollable = api_messages[initial_msg_count:]

        # 保留最近 keep_recent * 2 条消息（user + assistant 一对）
        keep_count = keep_recent * 2

        # 查找现有摘要区
        # 注意（缺陷根因）：压缩重排后摘要总在滚动区开头（下标 0），旧实现按
        # 「摘要之前的内容才可压缩」算出 to_compress = scrollable[:0] = 空，
        # 于是第二次及以后的压缩永远「没内容可压」直接返回 None —— 上下文
        # 从此只增不减，最终撞模型窗口硬上限被判死。
        # 正确语义：可压缩的是「摘要之后新增的滚动区」。
        summary_idx = None
        for i, msg in enumerate(scrollable):
            content = msg.get("content", "")
            if isinstance(content, str) and content.startswith("[CONTEXT_SUMMARY]"):
                summary_idx = i
                break

        rest_start = (summary_idx + 1) if summary_idx is not None else 0
        rest = scrollable[rest_start:]

        if len(rest) <= keep_count:
            # 新增内容太少：只有工具结果可截断，但「保留最近 keep_count 条」本身
            # 可能已经塞满窗口（超大工具结果 / 图像段）。此时轻量压缩压不动，
            # 必须允许丢消息（激进压缩），否则上下文永远降不下来（12:16 现场）。
            light_msgs, light_stats = self._light_compress(
                api_messages, initial_msg_count, current_tokens, max_context
            )
            if light_stats and self._water_ratio(
                int(light_stats.get("tokens_after", 0) or 0),
                max_context,
                self._output_reserve(max_context),
            ) < float(getattr(self._compress_config, "compress_threshold", 0.85)):
                return light_msgs, light_stats
            return self._aggressive_compress(
                api_messages,
                initial_msg_count,
                max_context,
                self._output_reserve(max_context),
                float(getattr(self._compress_config, "compress_threshold", 0.85)),
            ) if (light_stats or current_tokens) else (api_messages, None)
        kept_offset = len(rest) - keep_count
        to_compress = rest[:kept_offset]
        kept_scrollable = rest[kept_offset:]
        kept_abs_start = rest_start + kept_offset

        if not to_compress:
            return api_messages, None

        # 提取关键信息（调用 LLM）
        new_summary = self._generate_summary(to_compress)
        if new_summary is None:
            # LLM 摘要失败（网络/超时/超窗）绝不能直接放弃压缩：那等于把
            # 「已接近窗口上限」的上下文原样再发一次，必然撞硬上限判死。
            # 降级为机械压缩：丢弃早期消息，保留角色输入摘要占位。
            return self._mechanical_compress(
                api_messages, initial_msg_count, current_tokens, max_context,
                to_compress, kept_scrollable, rest_start, kept_offset,
                summary_idx, scrollable,
            )

        # 合并到现有摘要
        existing_summary = ""
        if summary_idx is not None:
            existing_content = scrollable[summary_idx].get("content", "")
            if isinstance(existing_content, str):
                # 移除 [CONTEXT_SUMMARY] 前缀
                existing_summary = existing_content.replace("[CONTEXT_SUMMARY]", "", 1).strip()

        if existing_summary:
            merged_summary = self._merge_summaries(existing_summary, new_summary)
        else:
            merged_summary = new_summary

        # 重构 api_messages
        summary_msg = {"role": "user", "content": f"[CONTEXT_SUMMARY]\n{merged_summary}"}
        new_messages = fixed_messages + [summary_msg] + kept_scrollable

        # 新旧下标映射（供图像生命周期重排锚点）：
        # 固定区原样保留（0..initial_msg_count-1）→ 摘要消息（-1）→ 保留下来的滚动区
        index_map = list(range(initial_msg_count))
        index_map.append(-1)  # 新生成的摘要消息，无旧下标
        index_map.extend(range(initial_msg_count + kept_abs_start,
                               initial_msg_count + len(scrollable)))
        self._last_index_map = index_map

        # 截断历史工具结果
        new_messages = self._truncate_tool_results(new_messages, initial_msg_count)

        # 统计（前后统一用估算口径，便于如实反映压缩效果）
        baseline_tokens = _estimate_messages_tokens(api_messages)
        new_tokens = _estimate_messages_tokens(new_messages)
        ratio_before = baseline_tokens / max_context
        ratio_after = new_tokens / max_context

        stats = {
            "ratio_before": ratio_before,
            "ratio_after": ratio_after,
            "tokens_before": baseline_tokens,
            "tokens_after": new_tokens,
            "compressed_turns": len(to_compress),
            "mode": "full",
            "timestamp": datetime.now().isoformat(),
        }

        logger.info(
            f"完整压缩: {ratio_before:.0%} → {ratio_after:.0%} "
            f"(压缩 {len(to_compress)} 条消息)"
        )

        return new_messages, stats

    def _mechanical_compress(
        self,
        api_messages: list,
        initial_msg_count: int,
        current_tokens: int,
        max_context: int,
        to_compress: list,
        kept_scrollable: list,
        rest_start: int,
        kept_offset: int,
        summary_idx,
        scrollable: list,
    ) -> Tuple[list, Optional[Dict]]:
        """机械压缩（LLM 摘要不可用时的兜底）：丢弃早期消息，保留角色输入摘要。

        相比「什么都不做」，机械压缩至少把上下文从超窗拉回可用区间，
        让任务能继续推进到 done；摘要信息丢失是次优结果，但远好于任务被
        硬熔断终止。
        """
        fixed_messages = api_messages[:initial_msg_count]

        # 尽力保留：被丢弃区间里的用户输入 + assistant 文本要点（前 200 字）
        notes = []
        for msg in to_compress:
            role = msg.get("role", "")
            content = msg.get("content", "")
            if not isinstance(content, str):
                continue
            if role == "user":
                notes.append(f"- [用户] {content.strip()[:200]}")
            elif role == "assistant" and content.strip():
                notes.append(f"- [助手] {content.strip()[:200]}")
        note_text = "\n".join(notes[:20])  # 最多保留 20 条，避免摘要本身过大

        existing_summary = ""
        if summary_idx is not None and summary_idx < len(scrollable):
            old = scrollable[summary_idx].get("content", "")
            if isinstance(old, str):
                existing_summary = old.replace("[CONTEXT_SUMMARY]", "", 1).strip()

        merged = ""
        if existing_summary:
            merged += existing_summary + "\n"
        merged += "(以下为压缩摘要不可用时自动保留的要点)\n" + note_text

        summary_msg = {"role": "user", "content": f"[CONTEXT_SUMMARY]\n{merged}"}
        new_messages = fixed_messages + [summary_msg] + kept_scrollable

        index_map = list(range(initial_msg_count))
        index_map.append(-1)
        index_map.extend(range(initial_msg_count + rest_start + kept_offset,
                               initial_msg_count + len(scrollable)))
        self._last_index_map = index_map

        new_messages = self._truncate_tool_results(new_messages, initial_msg_count)
        new_tokens = _estimate_messages_tokens(new_messages)
        ratio_before = current_tokens / max_context if max_context else 0
        ratio_after = new_tokens / max_context if max_context else 0
        stats = {
            "ratio_before": ratio_before,
            "ratio_after": ratio_after,
            "tokens_before": current_tokens,
            "tokens_after": new_tokens,
            "compressed_turns": len(to_compress),
            "mode": "mechanical",
            "timestamp": datetime.now().isoformat(),
        }
        logger.warning(
            f"机械压缩（LLM 摘要不可用）: {ratio_before:.0%} → {ratio_after:.0%} "
            f"(丢弃 {len(to_compress)} 条历史消息)"
        )
        return new_messages, stats

    def _shrink_message(self, msg, cap: int) -> dict:
        """把单条消息压成短文本：图像段→占位符，超长文本→截断。"""
        content = msg.get("content", "")
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") in ("image_url", "input_image"):
                        parts.append("[历史图像已省略]")
                    else:
                        parts.append(str(part.get("text", "")))
            content = "\n".join(parts)
        if not isinstance(content, str):
            content = str(content)
        if len(content) > cap:
            content = content[:cap] + f"\n... (已截断 {len(content) - cap} 字符)"
        out = dict(msg)
        out["content"] = content
        return out


    def _aggressive_compress(
        self,
        api_messages: list,
        initial_msg_count: int,
        max_context: int,
        reserve: int,
        threshold: float,
    ) -> Tuple[list, Optional[Dict]]:
        """激进压缩（兜底）：只保留最近 1~2 条消息 + 摘要，并截断所有大内容。

        现场（12:16）：轻量压缩报「114% → 81%（压缩 0 条消息）」，完整压缩又因
        「摘要之后的滚动区条数 ≤ keep_count」退化成轻量压缩 = 没做 → 再发一次
        照样 400 → 熔断。真正占满窗口的是「保留最近 N 轮」里的超大工具结果 /
        图像段，必须允许把它们也压掉，否则上下文永远降不下来。
        """
        fixed = api_messages[:initial_msg_count]
        scrollable = api_messages[initial_msg_count:]
        rest_start = 0
        existing_summary = ""
        if scrollable and isinstance(scrollable[0].get("content"), str) \
                and scrollable[0]["content"].startswith("[CONTEXT_SUMMARY]"):
            existing_summary = scrollable[0]["content"].replace("[CONTEXT_SUMMARY]", "", 1).strip()
            rest_start = 1
        rest = scrollable[rest_start:]
        if not rest:
            return api_messages, None

        before_tokens = _estimate_messages_tokens(api_messages)
        best_msgs = None
        best_stats = None
        best_map: List[int] = []

        # 当前这一轮的「用户请求」必须钉住：否则激进压缩把最近 2 条（往往是
        # tool_result / 视频证据）留下、把用户的原始需求丢掉，模型醒来就不知道
        # 自己在干什么了。
        pinned_idx = None
        for idx in range(len(rest) - 1, -1, -1):
            m = rest[idx]
            if m.get("role") == "user" and isinstance(m.get("content"), str) \
                    and not m["content"].startswith("["):
                pinned_idx = idx
                break

        for keep_n in (2, 1):
            keep_n = min(keep_n, len(rest))
            tail_start = len(rest) - keep_n
            if pinned_idx is not None and pinned_idx < tail_start and len(rest) > 1:
                # 钉住用户请求 + 最近消息：只丢中间那段历史
                keep_indices = [pinned_idx] + list(range(tail_start, len(rest)))
                tail_start = pinned_idx
            else:
                keep_indices = list(range(tail_start, len(rest)))
            drop_indices = [i for i in range(len(rest)) if i not in keep_indices]
            drop_n = len(drop_indices)
            kept = [rest[i] for i in keep_indices]
            kept_abs_indices = [
                initial_msg_count + rest_start + i for i in keep_indices
            ]
            notes = []
            for m in (rest[i] for i in drop_indices):
                c = m.get("content", "")
                role = m.get("role", "")
                if isinstance(c, str) and role in ("user", "assistant"):
                    notes.append(f"- [{role}] {c.strip()[:160]}")
            for cap in (2000, 600, 200):
                trimmed = [self._shrink_message(m, cap) for m in kept]
                merged = existing_summary
                if notes:
                    tail = "(激进压缩丢弃的消息要点)\n" + "\n".join(notes[:12])
                    merged = (merged + "\n" + tail) if merged else tail
                msgs = list(fixed)
                if merged:
                    msgs.append({"role": "user", "content": f"[CONTEXT_SUMMARY]\n{merged}"})
                msgs.extend(trimmed)

                index_map = list(range(initial_msg_count))
                if merged:
                    index_map.append(-1)
                index_map.extend(kept_abs_indices)
                tokens = _estimate_messages_tokens(msgs)
                ratio = self._water_ratio(tokens, max_context, reserve)
                stats = {
                    "ratio_before": before_tokens / max_context if max_context else 0.0,
                    "ratio_after": tokens / max_context if max_context else 0.0,
                    "tokens_before": before_tokens,
                    "tokens_after": tokens,
                    "compressed_turns": drop_n,
                    "mode": "aggressive",
                    "timestamp": datetime.now().isoformat(),
                }
                # 记录当前最激进结果（循环是逐步加压的，后面的只会更小）
                best_msgs, best_stats, best_map = msgs, stats, index_map
                if ratio < threshold:
                    self._last_index_map = index_map
                    logger.warning(
                        f"激进压缩: {stats['ratio_before']:.0%} → {stats['ratio_after']:.0%} "
                        f"(丢弃 {drop_n} 条历史消息，保留 {keep_n} 条，单条上限 {cap} 字符)"
                    )
                    return msgs, stats

        if best_stats is not None:
            self._last_index_map = best_map
            logger.warning(
                f"激进压缩（已压到极限）: {best_stats['ratio_before']:.0%} → "
                f"{best_stats['ratio_after']:.0%}"
            )
        return (best_msgs or api_messages), best_stats


    def _light_compress(
        self,
        api_messages: list,
        initial_msg_count: int,
        current_tokens: int,
        max_context: int,
    ) -> Tuple[list, Optional[Dict]]:
        """执行轻量压缩（仅截断工具结果，不做 LLM 摘要）。

        适用于恢复期内或工具结果膨胀的场景。
        """
        new_messages = self._truncate_tool_results(api_messages, initial_msg_count)
        new_tokens = _estimate_messages_tokens(new_messages)
        # 轻量压缩只截断文本、不重排消息列表 → 图像锚点无需重排
        self._last_index_map = []

        # 前后必须同口径比较：current_tokens 可能来自 API 真实 prompt_tokens，
        # 拿它跟「截断后的本地估算值」比，估算一偏高就会得出「没有减少」的
        # 错误结论并放弃压缩（旧实现的隐形坑）。
        baseline_tokens = _estimate_messages_tokens(api_messages)
        if new_tokens >= baseline_tokens:
            # 没有减少，说明没有可截断的工具结果
            return api_messages, None

        ratio_before = baseline_tokens / max_context
        ratio_after = new_tokens / max_context

        stats = {
            "ratio_before": ratio_before,
            "ratio_after": ratio_after,
            "tokens_before": current_tokens,
            "tokens_after": new_tokens,
            "mode": "light",
            "timestamp": datetime.now().isoformat(),
        }

        logger.info(
            f"轻量压缩: {ratio_before:.0%} → {ratio_after:.0%} "
            f"(仅截断工具结果)"
        )

        return new_messages, stats

    def _generate_summary(self, messages: List[Dict]) -> Optional[str]:
        """调用 LLM 生成对话摘要。

        Args:
            messages: 待压缩的对话消息列表

        Returns:
            摘要文本，None 表示失败
        """
        if not self._llm_chat_fn:
            logger.warning("LLM 调用函数未注入，无法生成摘要")
            return None

        # 格式化对话记录
        conversation = []
        for msg in messages:
            role = msg.get("role", "")
            content = msg.get("content", "")
            if not isinstance(content, str):
                continue
            # 旧摘要由调用方单独合并，不作为对话内容再送一次
            if content.startswith("[CONTEXT_SUMMARY]"):
                continue
            conversation.append(f"[{role}] {content[:1200]}")
        conversation_text = "\n".join(conversation)

        # 加载 Prompt
        prompt_template = _load_prompt("summary_prompt.txt")
        if not prompt_template:
            prompt_template = self._get_builtin_summary_prompt()

        prompt = prompt_template.replace("{conversation_turns}", conversation_text)

        try:
            summary_timeout = int(getattr(self._compress_config, "summary_timeout", 120))
            summary_temp = float(
                getattr(self._compress_config, "summary_temperature", 0.1)
            )
            summary_max_tokens = int(
                getattr(self._compress_config, "summary_max_tokens", 2048)
            )

            import time

            start = time.time()
            response = self._llm_chat_fn(
                prompt,
                temperature=summary_temp,
                max_tokens=summary_max_tokens,
                timeout=float(summary_timeout),
            )
            elapsed = time.time() - start

            if not response:
                if elapsed >= summary_timeout * 0.9:
                    logger.warning(f"LLM 摘要疑似超时（耗时 {elapsed:.1f}s，阈值 {summary_timeout}s）")
                else:
                    logger.warning(f"LLM 摘要返回空响应（耗时 {elapsed:.1f}s）")
                return None

            logger.info(f"LLM 摘要成功（耗时 {elapsed:.1f}s）")
            return response

        except Exception as e:
            logger.error(f"生成摘要失败: {e}")
            return None

    def _merge_summaries(self, existing: str, new: str) -> str:
        """合并旧摘要和新摘要。

        简化实现：按 section 合并去重。
        """
        sections = ["已完成任务", "关键决策", "用户偏好", "未解决问题", "代码变更历史"]
        merged_parts = []

        for section in sections:
            existing_section = self._extract_section(existing, section)
            new_section = self._extract_section(new, section)

            if existing_section or new_section:
                merged_parts.append(f"## {section}")
                # 去重合并
                lines = set()
                for line in (existing_section + "\n" + new_section).split("\n"):
                    line = line.strip()
                    if line.startswith("- "):
                        lines.add(line)
                for line in sorted(lines):
                    merged_parts.append(line)

        return "\n".join(merged_parts) if merged_parts else new

    def _extract_section(self, text: str, section_name: str) -> str:
        """从摘要文本中提取指定 section 的内容。"""
        pattern = rf"##\s*{re.escape(section_name)}\s*\n(.*?)(?=\n##|$)"
        match = re.search(pattern, text, re.DOTALL)
        return match.group(1).strip() if match else ""

    def _truncate_tool_results(
        self, messages: list, initial_msg_count: int
    ) -> list:
        """截断历史轮次中的大工具结果。

        对应设计文档第五章 5.7 节。

        当前轮完整保留，历史轮（2 轮及以前）的工具结果按策略截断。
        """
        if len(messages) <= initial_msg_count + 4:
            return messages

        # 截断边界：最近 N 条消息保持原文，更早的工具结果一律压缩。
        # 缺陷说明（根因之一）：旧实现用「倒数第二个 user 消息」划分历史轮，
        # 但本项目工具结果是 role=system、同一 Query 内只有开头一条 user 消息，
        # prev_turn_start 恒等于 initial_msg_count → 截断区间恒为空，
        # 单 Query 数百轮工具结果一行都没被截断，上下文只增不减。
        keep_recent_messages = int(
            getattr(self._compress_config, "keep_recent_messages", 6) or 6
        )
        cutoff = max(initial_msg_count, len(messages) - keep_recent_messages)

        # 截断 cutoff 之前的工具结果
        new_messages = list(messages)
        large_threshold = int(
            getattr(self._compress_config, "file_view_large_threshold", 50)
        )
        truncate_lines = int(
            getattr(self._compress_config, "tool_result_truncate_lines", 20)
        )

        for i in range(initial_msg_count, cutoff):
            msg = new_messages[i]
            content = msg.get("content", "")
            if not isinstance(content, str):
                continue

            # 检测工具结果（按真实格式 `[<tool>] 工具执行结果：` 判定）
            if _is_tool_result(msg):
                lines = content.split("\n")
                if len(lines) > large_threshold:
                    # 大工具结果（如整文件 file_view）：保留首尾各 5 行，中段折叠
                    new_messages[i] = {
                        "role": msg["role"],
                        "content": self._truncate_file_view(content, large_threshold),
                    }
                else:
                    new_messages[i] = {
                        "role": msg["role"],
                        "content": self._truncate_content(content, truncate_lines),
                    }

        return new_messages

    def _truncate_content(self, content: str, max_lines: int) -> str:
        """截断长文本内容，保留最后 N 行。"""
        lines = content.split("\n")
        if len(lines) <= max_lines:
            return content

        truncated = lines[-max_lines:]
        header = f"... (省略前 {len(lines) - max_lines} 行)\n"
        return header + "\n".join(truncated)

    def _truncate_file_view(self, content: str, threshold: int) -> str:
        """截断大 file_view 结果：保留前 5 行 + 后 5 行。"""
        lines = content.split("\n")
        if len(lines) <= threshold:
            return content

        head = lines[:5]
        tail = lines[-5:]
        middle = f"... (省略 {len(lines) - 10} 行)"
        return "\n".join(head + [middle] + tail)

    def _is_likely_ending(self, messages: list) -> bool:
        """结束检测：判断用户是否可能结束对话。

        对应设计文档第五章 5.8 节。
        """
        # 获取最后的用户消息
        last_user_msg = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                content = msg.get("content", "")
                if isinstance(content, str):
                    last_user_msg = content
                break

        if not last_user_msg:
            return False

        # 信号 1: 包含结束关键词且后无具体指令
        for keyword in self._END_KEYWORDS:
            if keyword in last_user_msg:
                # 检查关键词后面是否紧跟具体指令
                after_keyword = last_user_msg.split(keyword, 1)[-1].strip()
                if len(after_keyword) > 20 or self._has_tech_keywords(after_keyword):
                    return False
                return True

        # 信号 2: 连续 2 轮用户输入 < 10 字符
        user_msgs = []
        for msg in reversed(messages):
            if msg.get("role") == "user":
                content = msg.get("content", "")
                if isinstance(content, str) and not content.startswith("["):
                    user_msgs.append(content)
                if len(user_msgs) >= 2:
                    break

        if len(user_msgs) >= 2 and all(len(m) < 10 for m in user_msgs):
            return True

        # 信号 3: 距上次工具调用已超过 3 轮
        # 统计最近 6 条消息中是否有工具结果（按真实格式判定）
        recent = messages[-6:] if len(messages) >= 6 else messages
        has_tool_result = any(_is_tool_result(msg) for msg in recent)
        if not has_tool_result and len(user_msgs) >= 3:
            return True

        return False

    def _has_tech_keywords(self, text: str) -> bool:
        """检查文本中是否包含技术关键词。"""
        text_lower = text.lower()
        for kw in self._TECH_KEYWORDS:
            if kw.lower() in text_lower:
                return True
        return False

    def _get_builtin_summary_prompt(self) -> str:
        """内置摘要 Prompt。"""
        return (
            "你是一个对话摘要专家。以下是一个 AI 编程助手与用户的早期对话记录。\n"
            "请提取关键信息，按以下结构输出：\n\n"
            "## 已完成任务\n"
            "- [文件名] [操作] [简述]\n\n"
            "## 关键决策\n"
            "- [决策内容] [原因]\n\n"
            "## 用户偏好（本次 Session）\n"
            "- [偏好描述]\n\n"
            "## 未解决问题\n"
            "- [问题描述]\n\n"
            "## 代码变更历史\n"
            "- [文件名]: [版本演进]\n\n"
            "要求：\n"
            "1. 丢弃闲聊、重复信息、已过时的上下文\n"
            "2. 每条不超过一行\n"
            "3. 如果某类信息没有，留空该 section\n"
            "4. 保持中文\n\n"
            "对话记录：\n"
            "{conversation_turns}"
        )


def _dict_to_namespace(d: dict):
    """递归将 dict 转为 SimpleNamespace。"""
    from types import SimpleNamespace

    if not isinstance(d, dict):
        return d
    return SimpleNamespace(
        **{k: _dict_to_namespace(v) for k, v in d.items()}
    )
