import re


def strip_thinking(text: str) -> str:
    """过滤掉 LLM 的思考过程"""
    # 匹配 <think>...</think> 或  思考过程
    patterns = [
        r'<think>.*?</think>',
        # 仅当"思考过程"作为独立行开头时才匹配，最多向下吞 20 行，防止无限误伤
        r'(?:^|\n)\s*思考过程[：:]\s*(?:[^\n]*\n){0,20}?(?=\n\s*<|$)',
    ]
    for p in patterns:
        text = re.sub(p, '', text, flags=re.DOTALL)

    # 不去除首尾空行，直接return
    return text


# 协议自述行识别：LLM 有时会把系统提示词里「工具/done 必须分轮」的规则
# 复述成正文（如「这次回复不能加 `<done>` 标签。」），这是内部机制，
# 用户不需要看到，也会污染对话历史诱导后续轮次继续模仿。
_PROTOCOL_META_PREFIX = (
    r'^[（(\s]*(?:这|本|此)(?:一)?(?:次)?(?:回复|回答|轮|轮次|轮对话)?'
)
_PROTOCOL_META_PATTERNS = [
    # 「这次回复不能加 <done> 标签」类
    re.compile(
        _PROTOCOL_META_PREFIX + r'[^。\n]{0,24}?'
        r'(?:不能|不可|不得|禁止|不要|严禁|无需|不需要|不用)[^。\n]{0,12}?'
        r'(?:<done>|`done`|\bdone\b)',
        re.IGNORECASE,
    ),
    # 「这一轮不能同时输出工具和 <done>」类
    re.compile(
        _PROTOCOL_META_PREFIX + r'[^。\n]{0,16}?'
        r'(?:不能|不可|不得|禁止|不要|严禁)[^。\n]{0,16}?'
        r'(?:输出)?[^。\n]{0,8}?工具[^。\n]{0,12}?(?:<done>|done)',
        re.IGNORECASE,
    ),
    # 「本次回复只输出工具」类
    re.compile(
        _PROTOCOL_META_PREFIX + r'[^。\n]{0,24}?'
        r'(?:只|仅)[^。\n]{0,12}?(?:调用|输出|执行)[^。\n]{0,12}?工具',
        re.IGNORECASE,
    ),
    # 「这次回复不能输出工具」类
    re.compile(
        _PROTOCOL_META_PREFIX + r'[^。\n]{0,24}?'
        r'(?:不能|不可|不得|禁止|不要|严禁)[^。\n]{0,12}?工具',
        re.IGNORECASE,
    ),
]


def strip_protocol_meta(text: str) -> str:
    """去掉 LLM 自述工具/done 协议的整行文本。

    仅删除「整行都是协议自述」的句子，不影响正常正文；空行与其余内容保持原样。
    """
    if not text:
        return text
    kept = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and any(p.search(stripped) for p in _PROTOCOL_META_PATTERNS):
            continue
        kept.append(line)
    return "\n".join(kept)




