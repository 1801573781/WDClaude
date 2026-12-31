import json
import logging
import re
from pathlib import Path

from wdclaude.utility.config_loader import global_cfg
from wdclaude.utility.file_tool import file_view, file_create, file_str_replace
from wdclaude.utility.llm_api_msg import project_root_mgr
from wdclaude.llm_tool.cmd_bash import tool_bash

logger = logging.getLogger(__name__)

# ======================== XML 标签集中管理 ========================
# 所有 XML 工具标签（用于标签泄露清理和识别）。
# 新增工具时必须同步更新这三个常量，其他地方全部引用它们。
_ALL_XML_TAGS = {"create", "str_replace", "bash", "done", "todowrite", "file_view", "excel_view", "use_skill", "old", "new", "AskUserQuestion", "get_file_context", "web_search", "web_fetch", "view_image", "image_generate", "video_generate", "video_info", "video_grab"}

# 容器标签（需要闭合标签的，如 <create>...</create>）
# 修复：todowrite 此前遗漏，导致其开标签正则虽已定义但 strict 循环永远遍历不到，标签永不解析
_CONTAINER_TAGS = {"create", "str_replace", "bash", "done", "todowrite"}

# 自闭合标签（如 <file_view path="..."/>）
_SELF_CLOSING_TAGS = {"file_view", "excel_view", "use_skill", "AskUserQuestion", "get_file_context", "web_search", "web_fetch", "view_image", "image_generate", "video_generate", "video_info", "video_grab"}

# 属性序列片段（strict，双引号值）：任意属性名 + 双引号值（值内可含 > / 等特殊字符），重复 1+ 次。
# 用于属性顺序无关的标签匹配：LLM 交换属性顺序（如 max_results 写在 query 之前）时不再失配。
_ATTR_SEQ = r'(?:[a-zA-Z_][\w-]*\s*=\s*"[^"]*"\s*)+'

# 属性序列片段（loose，兼容单/双引号值），用于 reasoning_content 兜底解析
_ATTR_SEQ_LOOSE = r"""(?:[a-zA-Z_][\w-]*\s*=\s*["'][^"']*["']\s*)+"""


# ======================== DSML 函数调用标记归一化（wc-5 现场） ========================
# DeepSeek 系模型有时不走项目的 XML 工具协议，而是输出服务端工具调用标记
# （DSML 形态：标记内嵌调用名与参数块）。此类文本 strict/loose/lenient 均解析
# 不出工具 → 工具不执行，原始标记被当作正文展示给用户（wc-5 现场）。
# 处置：parse_tools 入口先把调用块翻译为项目标准 XML 工具标签，再走既有解析链；
# 翻译成功的调用与原生 XML 调用行为一致。
# 注：标记中的竖线为全角 U+FF5C 或 ASCII 竖线，此处用转义/类拼装，
# 避免源码中出现完整标记字面量（文件内容本身会被其他解析逻辑读取）。

_DSML_BAR = "[\uff5c|]"
_DSML_MARK = r'<\s*/?\s*' + _DSML_BAR + r'{1,2}\s*DSML\s*' + _DSML_BAR + r'{1,2}\s*'
# 任意 DSML 标记（包裹/闭合，含带属性的 invoke），用于残留清理
_DSML_TAG_RE = re.compile(_DSML_MARK + r'[A-Za-z_][\w-]*(?:\s[^<>]*?)?\s*/?>', re.IGNORECASE)
# invoke 开标签：DSML 标记 + invoke name="tool_name" 属性
_DSML_INVOKE_OPEN_RE = re.compile(
    _DSML_MARK + r'invoke\s*(?P<attrs>[^>]*)>', re.IGNORECASE)
# invoke 块边界：invoke / calls / function_calls 的开或闭标签
_DSML_BOUNDARY_RE = re.compile(
    _DSML_MARK + r'(?:invoke|function_calls|calls)\b[^>]*>', re.IGNORECASE)
# 参数块：<｜DSML｜ parameter name="key">值</｜DSML｜ parameter>
# 或 <parameter name="key">值</parameter>（DSML 前缀可缺省）
_DSML_PARAM_RE = re.compile(
    r'(?:' + _DSML_MARK + r'|<\s*)parameter\b(?P<attrs>[^>]*)>(?P<value>.*?)'
    r'(?:(?:' + _DSML_MARK + r'|<\s*/\s*)parameter\s*>|$)',
    re.DOTALL | re.IGNORECASE)


def _normalize_dsml_choices(value: str) -> str:
    """DSML 的 choices 参数归一化：支持 JSON 数组形态（["A","B"] -> A,B）。"""
    text = (value or "").strip()
    if text.startswith("["):
        text = re.sub(r"[\[\]\"']", "", text)
        text = re.sub(r'\s*,\s*', ',', text).strip()
    return text


def _dsml_quote(v) -> str:
    """属性值归一化：双引号换单引号，避免破坏 _ATTR_SEQ 的双引号属性匹配。"""
    return str(v).replace('"', "'")


def _dsml_build_tool_xml(tag: str, params: dict) -> str:
    """把 DSML 参数表翻译为项目标准 XML 工具标签文本。"""
    def _attrs(keys):
        parts = []
        for k in keys:
            v = params.get(k)
            if v is not None and str(v).strip() != "":
                parts.append(f'{k}="{_dsml_quote(v)}"')
        return " ".join(parts)

    if tag in _CONTAINER_TAGS:
        attrs = _attrs(("path", "summary"))
        if tag == "str_replace":
            body = (f"<old>{params.get('old', '')}</old>\n"
                    f"<new>{params.get('new', '')}</new>")
        elif tag == "bash":
            body = params.get("command", params.get("content", ""))
        elif tag == "done":
            body = params.get("message", params.get("content", ""))
        else:  # create / todowrite
            body = params.get("content", "")
        open_tag = f"<{tag} {attrs}>" if attrs else f"<{tag}>"
        return f"{open_tag}{body}</{tag}>"

    # 自闭合工具：DSML 参数全量展开为属性
    attrs = _attrs(list(params.keys()))
    return f"<{tag} {attrs}/>" if attrs else f"<{tag}/>"


def _dsml_build_generic_tool_xml(tag: str, params: dict) -> str:
    """提供者工具（非内建，如 cua_*）归一化为通用逃逸标签（tool name= 形态）。"""
    body = json.dumps(params or {}, ensure_ascii=False)
    lt, gt = chr(60), chr(62)
    return f'{lt}tool name="{_dsml_quote(tag)}"{gt}{body}{lt}/tool{gt}'


def _normalize_dsml_tool_markup(response: str) -> str:
    """把 DSML 函数调用标记翻译为项目标准 XML 工具标签（parse_tools 入口预处理）。

    覆盖三类现场（wc-5 / wc-6）：
    1) 完整调用块：invoke + parameter 块 -> 标准 XML 工具标签；
    2) 内联属性形态：<... invoke name="file_view" path="..." limit="80"/>；
    3) 孤立残留：正文里只剩 </... parameter>、</... invoke>、</... calls>
       （模型在输出标准 XML 之后又追加了 DSML 闭合标签，此前被当作正文展示）。

    只要文本中出现 DSML 关键字就介入；翻译后残留标记统一清理。
    未命中时原样返回（零开销、零回归）。
    """
    if not response or "dsml" not in response.lower():
        return response

    opens = list(_DSML_INVOKE_OPEN_RE.finditer(response))
    replacements = []  # (start, end, new_text)
    for idx, m in enumerate(opens):
        attrs = m.group("attrs") or ""
        name = (_extract_attr_lenient(attrs, "name") or "").strip().strip('"').strip("'")
        tag = name.split(".")[-1].strip() if name else ""
        if not tag:
            continue
        # 内建 XML 工具 → 标准 XML；其它（提供者工具，如 cua_*）→ 通用逃逸标签
        is_builtin_tag = tag in _ALL_XML_TAGS
        is_provider_tag = (not is_builtin_tag) and _is_known_tool_name(tag)
        if not is_builtin_tag and not is_provider_tag:
            continue

        body_start = m.end()
        # 块尾候选：下一个 invoke / calls / function_calls 的开或闭标签，或串尾，取最近者
        # （注意：不能用「任意 DSML 标签」定界，否则 </parameter> 会把
        #  多参数块截断，导致只解析到第一个参数）
        next_boundary = _DSML_BOUNDARY_RE.search(response, body_start)
        if next_boundary is not None:
            body_end = next_boundary.start()
            # 闭合标签一并吞掉；新的 invoke 开标签交由下一轮循环处理
            boundary_text = next_boundary.group(0)
            is_closing = bool(re.match(r'<\s*/', boundary_text))
            span_end = next_boundary.end() if is_closing else next_boundary.start()
        else:
            body_end, span_end = len(response), len(response)
        # 相邻 invoke 开标签更近时的边界保护（极端畸形输出）
        if idx + 1 < len(opens) and opens[idx + 1].start() < body_end:
            body_end = span_end = opens[idx + 1].start()

        body = response[body_start:body_end]

        # 内联属性形态（invoke 上直接带 path/limit/offset 等，而不是 parameter 块）
        params = {}
        for am in re.finditer(r'(?<![\w-])([a-zA-Z_][\w-]*)\s*=\s*"([^"]*)"', attrs):
            key, val = am.group(1), am.group(2)
            if key != "name":
                params[key] = val

        # parameter 块（更正式的形态）：覆盖内联属性中的同名项
        for pm in _DSML_PARAM_RE.finditer(body):
            pname = (_extract_attr_lenient(pm.group("attrs"), "name") or "").strip().strip('"').strip("'")
            if not pname:
                continue
            value = pm.group("value")
            if pname == "choices":
                value = _normalize_dsml_choices(value)
            params[pname] = value

        if is_builtin_tag:
            replacements.append((m.start(), span_end, _dsml_build_tool_xml(tag, params)))
        else:
            replacements.append((m.start(), span_end, _dsml_build_generic_tool_xml(tag, params)))

    converted = response
    for start, end, new_text in sorted(replacements, reverse=True):
        converted = converted[:start] + new_text + converted[end:]

    # 清理残留 DSML 包裹/闭合标记（calls / invoke / parameter 等），
    # 包括「无 invoke 开标签、只有残留闭合标签」的场景（wc-6）
    return _DSML_TAG_RE.sub("", converted)


def normalize_dsml_tool_markup(response: str) -> str:
    """公开入口：供 query_loop 在写入消息历史前归一化 DSML 残留（wc-6）。"""
    return _normalize_dsml_tool_markup(response)


def _is_known_tool_name(tag: str) -> bool:
    """判断工具名是否为已注册提供者工具（用于 DSML / 通用逃逸标签翻译）。

    注册表尚未 bootstrap（或测试环境）时，按 cua_ 前缀兜底识别 CU 工具。
    """
    if not tag:
        return False
    try:
        from wdclaude.llm_tool.registry import tool_registry
        if tool_registry.get_provider_of(tag) is not None:
            return True
    except Exception:
        pass
    return tag.startswith("cua_")


def _extract_attr(attrs: str, name: str):
    """从属性串中提取指定属性值（双引号形态）。未找到返回 None。

    负向后顾断言防止匹配到其他属性的尾部（如从 xpath 中误提取 path）。
    """
    m = re.search(rf'(?<![\w-]){name}\s*=\s*"([^"]*)"', attrs)
    return m.group(1) if m else None


def _extract_attr_loose(attrs: str, name: str):
    """从属性串中提取指定属性值（单/双引号均可）。未找到返回 None。"""
    m = re.search(rf"""(?<![\w-]){name}\s*=\s*["']([^"']*)["']""", attrs)
    return m.group(1) if m else None


def _extract_attr_lenient(attrs: str, name: str):
    """宽容属性提取：处理引号未闭合的畸形属性串（402 现场）。

    策略：
    1. 先尝试标准完整引号对提取；若值内疑似吞并了后续属性（含 name=" 残留特征），
       说明引号配对错位，转边界感知提取
    2. 边界感知：值取到下一个"属性名="边界或串末尾，剥除残余引号

    示例（402 现场）：
        attrs = 'max_results="5" query="深圳今天天气 2026年10月4日'
        max_results -> "5"（标准提取命中）
        query -> "深圳今天天气 2026年10月4日"（未闭合，边界感知取到串末尾）
    """
    m = re.search(rf'(?<![\w-]){name}\s*=\s*"([^"]*)"', attrs)
    if m:
        val = m.group(1)
        # 值内疑似吞并了后续属性（如 "5 query=" 或 "... choices="）→ 引号配对错位，转边界感知。
        # 检测特征：值中残留 "空格+属性名=" 边界（其后的引号可能已被误当作闭合引号消费）
        if not re.search(r'\s+[a-zA-Z_][\w-]*\s*=', val):
            return val
    # 边界感知提取：值 = 到下一个属性名= 边界之前或串末尾
    m = re.search(rf'(?<![\w-]){name}\s*=\s*(.+?)(?=\s+[a-zA-Z_][\w-]*\s*=|$)', attrs)
    if not m:
        return None
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1]
    elif val.startswith(('"', "'")):
        val = val[1:].rstrip('"\'')
    return val


def _final_clean_xml_tags(content: str) -> str:
    """最终安全网：移除内容中独占一行的 XML 工具标签残留。

    改进：只清除独占一行的标签（行首到行尾只有标签和空白），
    避免破坏文档内容中内嵌在表格、段落、代码块中的合法标签文本。
    LLM 输出的工具标签通常独占一行，而文档内容中的标签通常内嵌在文本中。
    """
    if not content:
        return content

    # 构建匹配所有标签的正则，只匹配独占一行的标签
    tags_or = '|'.join(_ALL_XML_TAGS)
    cleaned = re.sub(
        r'^[ \t]*</?(?:' + tags_or + r')(?:\s[^>]*)?/?>[ \t]*$',
        '',
        content,
        flags=re.MULTILINE
    )

    # DSML 残留标记（wc-6）：独占一行的 DSML 开/闭标签整行清除，
    # 避免模型在标准 XML 之后追加的 DSML 闭合标签被当作文件内容写入
    if "dsml" in cleaned.lower():
        cleaned = re.sub(
            r'^[ \t]*<[ \t]*/?[ \t]*' + _DSML_BAR + r'{1,2}[ \t]*DSML[ \t]*'
            + _DSML_BAR + r'{1,2}[ \t]*[A-Za-z_][\w-]*[ \t]*>[ \t]*$',
            '',
            cleaned,
            flags=re.MULTILINE | re.IGNORECASE
        )
    return cleaned


def _find_container_end(response: str, content_start: int,
                        open_tag_prefix: str, close_tag: str) -> int:
    """嵌套感知的容器闭合标签查找器（字符串 + Markdown 感知版）。

    从 content_start 位置开始逐字符扫描，跟踪以下状态：
    1. JSON 字符串状态（单双引号、三引号）
    2. Markdown 代码块状态（三反引号，可跨行）
    3. Markdown 行内代码状态（单反引号，不跨行）
    4. 同名标签的嵌套深度

    当处于字符串、代码块或行内代码中时，跳过所有标签匹配，
    彻底消除内容中出现同名标签关键字导致的误判。
    """
    depth = 1
    pos = content_start
    in_string = False
    string_char = None  # '"', "'", '"""', "'''"
    in_code_block = False   # Markdown 代码块（可跨行）
    in_inline_code = False  # Markdown 行内代码（不跨行）
    open_len = len(open_tag_prefix)
    close_len = len(close_tag)

    while pos < len(response) and depth > 0:
        if in_string:
            ch = response[pos]
            if ch == '\\':
                pos += 2  # 跳过转义字符及被转义字符
                continue
            if string_char in ('"""', "'''"):
                if response[pos:pos + 3] == string_char:
                    in_string = False
                    string_char = None
                    pos += 3
                    continue
            elif ch == string_char:
                in_string = False
                string_char = None
                pos += 1
                continue
            pos += 1
            continue

        # === Markdown 代码块检测（三反引号，可跨行）===
        if pos + 3 <= len(response) and response[pos:pos + 3] == '```':
            in_code_block = not in_code_block
            pos += 3
            if in_code_block:
                # 代码块开头：跳过语言标记（如 python）
                while pos < len(response) and response[pos] not in '\n\r':
                    pos += 1
            continue

        # === Markdown 行内代码检测（单反引号，不在代码块内时）===
        if not in_code_block and response[pos] == '`':
            in_inline_code = not in_inline_code
            pos += 1
            continue

        # 行内代码遇到换行自动结束
        if in_inline_code and response[pos] in '\n\r':
            in_inline_code = False
            pos += 1
            continue

        # 在代码块或行内代码中，跳过所有标签匹配
        if in_code_block or in_inline_code:
            pos += 1
            continue

        # 检查三引号开标签（""" 或 '''）  # noqa
        if pos + 3 <= len(response) and response[pos:pos + 3] in ('"""', "'''"):
            in_string = True
            string_char = response[pos:pos + 3]
            pos += 3
            continue

        ch = response[pos]
        if ch in ('"', "'"):
            in_string = True
            string_char = ch
            pos += 1
            continue

        # 检查开标签前缀（仅当不在字符串/代码块/行内代码内时生效）
        if (pos + open_len <= len(response)
                and response[pos:pos + open_len] == open_tag_prefix):
            after = pos + open_len
            if after < len(response) and response[after] in (' ', '>', '/', '\n', '\t', '\r'):
                depth += 1
                pos = after
                continue

        # 检查闭标签（仅当不在字符串/代码块/行内代码内时生效）
        if (pos + close_len <= len(response)
                and response[pos:pos + close_len] == close_tag):
            depth -= 1
            if depth == 0:
                return pos + close_len
            pos += close_len
            continue

        pos += 1

    return -1


def _extract_subtag_content(block: str, tag_name: str):
    """从块文本中提取子标签内容，支持嵌套感知。

    例如从 str_replace 块中提取 old 和 new 子标签的内容。
    当子标签内容中包含同名的闭标签时，仍能正确提取。

    返回 (content, end_pos, found)。
    - found=True 表示成功找到了闭合标签
    - found=False 表示未找到闭合标签（content 为补偿提取的内容）
    - 完全未找到开标签时返回 (None, -1, False)
    """
    open_tag = f'<{tag_name}>'
    close_tag_str = f'</{tag_name}>'
    open_prefix = f'<{tag_name}'

    start = block.find(open_tag)
    if start == -1:
        return None, -1, False

    content_start = start + len(open_tag)
    end_pos = _find_container_end(block, content_start, open_prefix, close_tag_str)

    if end_pos == -1:
        # 未闭合的子标签，取到块末尾
        return block[content_start:], len(block), False

    content = block[content_start:end_pos - len(close_tag_str)]
    return content, end_pos, True


def _parse_str_replace_block(block: str):
    """解析 str_replace 块，提取 old/new 子标签，并清理标签泄露。

    核心策略：
    1. 优先使用嵌套感知的 _extract_subtag_content 提取子标签
    2. 失败时回退到简单正则（兼容 LLM 输出的各种畸形情况）
    3. 无条件清理：无论提取结果如何，最后都使用 _final_clean_xml_tags 清理

    Returns:
        dict 或 None（解析失败时）
    """
    # 1. 从块开头提取外层 path/summary（属性顺序无关：先匹配属性串再提取）
    open_match = re.match(r'<str_replace\s+(' + _ATTR_SEQ + r')>', block)
    if not open_match:
        return None
    attrs = open_match.group(1)
    path = _extract_attr(attrs, "path") or ""
    summary = _extract_attr(attrs, "summary") or ""

    # 2. 提取 old 子标签（嵌套感知优先）
    old_content, old_end, old_found = _extract_subtag_content(block, "old")
    if old_content is None:
        return {
            "error": "str_replace 工具缺少 <old> 开标签，请检查 XML 格式。",
            "params": {"path": path, "summary": summary}
        }
    if not old_found:
        return {
            "error": "str_replace 工具中 old 子标签未闭合（缺少 /old 闭合标签），请补全后重新生成。",
            "params": {"path": path, "summary": summary}
        }

    # 3. 提取 new 子标签：嵌套感知 → 简单正则 → 末尾兜底
    new_content, new_end, new_found = _extract_subtag_content(block, "new")
    if new_content is None:
        new_match = re.search(r'<new>(.*?)</new>', block, re.DOTALL)
        if new_match:
            new_content = new_match.group(1)
            # new_found = True
        else:
            new_start = block.find('<new>')
            if new_start != -1:
                new_content = block[new_start + len('<new>'):]
                # new_found = False
            else:
                return None

    # 4. 标签泄露清理：无条件清理 old/new 中的 XML 标签残留
    # 使用 _ALL_XML_TAGS 动态构建清理列表，确保所有标签都被处理
    leaked_tags = [f'</{tag}>' for tag in _ALL_XML_TAGS]
    leaked_tags.extend([f'<{tag}>' for tag in _ALL_XML_TAGS])

    def _strip_leaked_tags(content: str) -> str:
        """递归剥离 content 末尾的泄露 XML 标签，并用正则做最终清理。"""
        if not content:
            return content
        changed = True
        while changed:
            changed = False
            for tag in leaked_tags:
                if content.endswith(tag):
                    content = content[:-len(tag)]
                    changed = True
                    break
            if not changed and content:
                stripped = content.rstrip()
                if stripped != content:
                    content = stripped
                    changed = True
        # 最终安全网：使用正则彻底清理所有 XML 标签残留
        return _final_clean_xml_tags(content)

    old_content = _strip_leaked_tags(old_content)
    new_content = _strip_leaked_tags(new_content)

    # 5. 清理子标签内容首尾空白（保留内部格式）
    if old_content.startswith('\n'):
        old_content = old_content[1:]
    if old_content.endswith('\n'):
        old_content = old_content[:-1]
    if new_content.startswith('\n'):
        new_content = new_content[1:]
    if new_content.endswith('\n'):
        new_content = new_content[:-1]

    return {
        "llm_tool": "str_replace",
        "params": {
            "path": path,
            "old": old_content,
            "new": new_content,
            "summary": summary,
        }
    }




def has_tool_tag_shape(text: str) -> bool:
    """安全网检测：正文中残留疑似工具标签形态的文本（402 现场）。

    LLM 输出畸形标签（如属性值引号未闭合）导致 strict/loose 均失配时，
    标签文本会被当作普通正文展示给用户——用户看到裸 XML 而非工具执行。
    此检测供 query_loop 判断"无工具但有标签形态"场景，触发格式纠错追问。

    只检测自闭合标签的形态（标签名 + 至少一个属性=），避免正文里提到
    <done> 字样造成误报。
    """
    # DSML 函数调用标记（wc-5 现场）：归一化层能翻译则正常解析；仍残留则视为
    # 标签形态，触发格式纠错追问，避免原始标记当正文展示
    if _DSML_INVOKE_OPEN_RE.search(text):
        return True

    # 通用逃逸标签（CU provider 工具 <tool name="cua_xxx">）：标签形态探测
    if _GENERIC_TOOL_OPEN_RE.search(text):
        return True

    for tag in _SELF_CLOSING_TAGS:
        if re.search(rf'<{tag}\s+[a-zA-Z_][\w-]*\s*=', text):
            return True
    # 方括号形态（408 现场）：[bash]cmd[/bash] 成对出现、[file_view path=..] 带属性，
    # 或 [tag attr="v"/] 自闭合形态。修复层未能产出工具时，走格式纠错追问。
    for tag in _CONTAINER_TAGS:
        if re.search(rf'\[\s*{tag}(?:\s[^\[\]]*?)?\][\s\S]{{0,4000}}\[\s*/\s*{tag}\s*\]', text):
            return True
    for tag in _SELF_CLOSING_TAGS:
        if re.search(rf'\[\s*{tag}\s+[a-zA-Z_][\w-]*\s*=', text) or \
                re.search(rf'\[\s*{tag}\s[^\[\]]*?/\s*\]', text):
            return True
    return False


def _parse_tools_lenient(response: str):
    """宽容解析层：处理引号未闭合 + 容器式误闭合的复合畸形标签（402 现场）。

    strict/loose 均要求属性值有完整引号对，无法解析：


    本层策略（仅在 strict/loose 均无工具时启用）：
    1. 匹配标签名 + 宽松属性段（引号可未闭合，值内可含 < / > 等字符）
    2. _extract_attr_lenient 边界感知提取属性值
    3. 剥除容器式误闭合尾（</tag>）或裸 > 后提取属性
    """
    tools = []
    consumed = []

    for tag in _SELF_CLOSING_TAGS:
        # 宽容匹配：<tag ...，以首个闭标签 </tag>、裸 > 或行尾结束（取最近者）。
        # 行尾兜底：输出被截断（流式中断/生成停止）时标签无任何结束符，
        # 如 402 变体 '<AskUserQuestion question="... choices="A,B'（串尾无 >）。
        pattern = rf'<{tag}\s.*?(?:</{tag}>|>|\n|$)'
        for m in _iter_outside_code(re.compile(pattern, re.DOTALL), response):
            raw = m.group(0)
            # 剥离容器式误闭合尾或裸 >
            inner = raw[len(f'<{tag}'):]
            inner = re.sub(rf'(?:</{tag}>|>)\s*$', '', inner)

            # 无任何属性形态则跳过（避免误吞纯文本）
            if not re.search(r'[a-zA-Z_][\w-]*\s*=', inner):
                continue

            def _pick(name, _inner=inner):
                return _extract_attr_lenient(_inner, name)

            if tag == "web_search":
                q = _pick("query")
                if not q:
                    continue
                params = {"query": q}
                mr = _pick("max_results")
                if mr and str(mr).isdigit():
                    params["max_results"] = int(mr)
                tools.append({"llm_tool": "web_search", "params": params})
            elif tag == "web_fetch":
                u = _pick("url")
                if not u:
                    continue
                tools.append({"llm_tool": "web_fetch", "params": {"url": u}})
            elif tag == "file_view":
                p = _pick("path")
                if not p:
                    continue
                params = {"path": p}
                for k in ("limit", "offset"):
                    v = _pick(k)
                    if v and str(v).isdigit():
                        params[k] = int(v)
                tools.append({"llm_tool": "file_view", "params": params})
            elif tag == "excel_view":
                p = _pick("path")
                if not p:
                    continue
                params = {"path": p}
                for k, t in (("sheet", str), ("start_row", int), ("end_row", int),
                             ("start_col", int), ("end_col", int)):
                    v = _pick(k)
                    if v:
                        try:
                            params[k] = t(v)
                        except (TypeError, ValueError):
                            pass
                tools.append({"llm_tool": "excel_view", "params": params})
            elif tag == "use_skill":
                n = _pick("name")
                if not n:
                    continue
                tools.append({"llm_tool": "use_skill", "params": {"name": n}})
            elif tag == "get_file_context":
                p = _pick("path")
                if not p:
                    continue
                params = {"path": p, "intent": _pick("intent") or ""}
                tools.append({"llm_tool": "get_file_context", "params": params})
            elif tag == "AskUserQuestion":
                q = _pick("question")
                if not q:
                    continue
                choices = _pick("choices")
                params = {"question": q}
                if choices:
                    params["choices"] = [c.strip() for c in choices.split(",") if c.strip()]
                tools.append({"llm_tool": "AskUserQuestion", "params": params})
            elif tag == "view_image":
                p = _pick("path")
                if not p:
                    continue
                params = {"path": p}
                for k in ("region", "focus"):
                    v = _pick(k)
                    if v:
                        params[k] = v
                tools.append({"llm_tool": "view_image", "params": params})
            elif tag == "image_generate":
                prompt = _pick("prompt")
                if not prompt:
                    continue
                params = {"prompt": prompt}
                for k in ("aspect_ratio", "area", "size", "output_format", "output_path"):
                    v = _pick(k)
                    if v:
                        params[k] = v
                n_val = _pick("n")
                if n_val and str(n_val).isdigit():
                    params["n"] = int(n_val)
                tools.append({"llm_tool": "image_generate", "params": params})
            elif tag == "video_generate":
                params = {}
                for k in ("prompt", "image", "resolution", "ratio", "output_path"):
                    v = _pick(k)
                    if v:
                        params[k] = v
                if not params.get("prompt") and not params.get("image"):
                    continue
                dur = _pick("duration")
                if dur and str(dur).isdigit():
                    params["duration"] = int(dur)
                ga = _pick("generate_audio")
                if ga:
                    params["generate_audio"] = str(ga).lower() in ("true", "1", "yes")
                tools.append({"llm_tool": "video_generate", "params": params})
            elif tag == "video_info":
                p = _pick("path")
                if not p:
                    continue
                tools.append({"llm_tool": "video_info", "params": {"path": p}})
            elif tag == "video_grab":
                p = _pick("path")
                if not p:
                    continue
                params = {"path": p}
                for k in ("t", "t1", "t2", "region", "detail"):
                    v = _pick(k)
                    if v:
                        params[k] = v
                tools.append({"llm_tool": "video_grab", "params": params})

            consumed.append(m.span())

    if not tools:
        return None

    # 从正文中剥除已修复的畸形标签，避免标签文本重复展示
    cleaned = response
    for start, end in sorted(consumed, reverse=True):
        cleaned = cleaned[:start] + cleaned[end:]

    remaining = cleaned.strip()
    remaining = re.sub(r'\n{3,}', '\n\n', remaining)
    return remaining, tools


def _repair_square_bracket_tools(response: str):
    """方括号工具标签修复层（408 现场）。

    LLM 误将工具标签输出为方括号形态（如 [bash]dir ...[/bash]）时，
    strict/loose/lenient 均无法解析：标签文本被当正文展示、工具从不执行，
    表现为"既没有输出工具，也没有输出 done"并触发连环追问。

    策略：仅在前面各层均未解析出工具时启用。把代码范围之外、成对出现的
    方括号容器标签与带属性的自闭合方括号标签转换为标准尖括号形态，
    再走一遍 strict 解析。只转换成对形态，避免误伤正文中孤立的
    [bash]、[done] 等普通方括号提及。
    """
    code_ranges = _find_markdown_code_ranges(response)
    replacements = []  # (start, end, new_text)，基于原始坐标从右往左回填
    container_spans = []

    # 1. 容器标签成对转换：[tag]...[/tag] / [tag attr=".."]...[/tag]
    for tag in _CONTAINER_TAGS:
        pair_pattern = re.compile(
            rf'\[\s*{tag}(\s[^\[\]]*?)?\]([\s\S]*?)\[\s*/\s*{tag}\s*\]'
        )
        for m in pair_pattern.finditer(response):
            if _is_position_in_code(m.start(), code_ranges):
                continue
            # 跳过与已收集范围重叠的匹配（嵌套方括号标签只修最外层）
            if any(cs <= m.start() < ce for cs, ce in container_spans):
                continue
            attrs = m.group(1) or ''
            content = m.group(2) or ''
            replacements.append(
                (m.start(), m.end(), f'<{tag}{attrs}>{content}</{tag}>')
            )
            container_spans.append((m.start(), m.end()))

    # 2. 自闭合标签：[tag attr="v"/] → <tag attr="v"/>（要求带 /，避免误吞正文提及）
    for tag in _SELF_CLOSING_TAGS:
        sc_pattern = re.compile(rf'\[\s*{tag}(\s[^\[\]]*?)?\s*/\s*\]')
        for m in sc_pattern.finditer(response):
            if _is_position_in_code(m.start(), code_ranges):
                continue
            # 跳过已被容器替换覆盖的范围，避免外层回填时内层修复被冲掉
            if any(cs <= m.start() < ce for cs, ce in container_spans):
                continue
            attrs = m.group(1) or ''
            replacements.append((m.start(), m.end(), f'<{tag}{attrs}/>'))

    if not replacements:
        return None

    repaired = response
    for start, end, new_text in sorted(replacements, reverse=True):
        repaired = repaired[:start] + new_text + repaired[end:]

    remaining, tools = _parse_tools_strict(repaired)
    if tools:
        return remaining, tools
    return None


_GENERIC_TOOL_RE = re.compile(
    r'<\s*tool\s+name\s*=\s*"(.*?)"\s*>([\s\S]*?)<\s*/\s*tool\s*>'
)
# 通用逃逸标签开标签 / 闭标签（分开定义：闭合可缺省，兼容模型漏写 </tool>）
_GENERIC_TOOL_OPEN_RE = re.compile(r'<\s*tool\s+name\s*=\s*"([^"]*)"\s*>')
_GENERIC_TOOL_CLOSE_RE = re.compile(r'<\s*/\s*tool\s*>')


def _iter_generic_tool_blocks(response: str):
    """枚举通用逃逸标签块（闭合标签可缺省，兼容模型漏写 </tool>）。

    返回 [(name, body, start, end), ...]。
    未闭合时 body 取到下一个 <tool name="..."> 开标签或文本末尾为止
    （现场：DeepSeek 连续输出多个 <tool name="cua_...">{json} 且全都不写 </tool>）。
    """
    opens = list(_GENERIC_TOOL_OPEN_RE.finditer(response))
    blocks = []
    for i, m in enumerate(opens):
        body_start = m.end()
        next_open = opens[i + 1].start() if i + 1 < len(opens) else len(response)
        close_m = _GENERIC_TOOL_CLOSE_RE.search(response, body_start, next_open)
        if close_m is not None:
            body_end, span_end = close_m.start(), close_m.end()
        else:
            body_end, span_end = next_open, next_open
        blocks.append((m.group(1) or "", response[body_start:body_end],
                       m.start(), span_end))
    return blocks


def _extract_json_object(text: str):
    """从文本中提取首个平衡的 JSON 对象（容忍尾部多余文本）。失败返回 None。"""
    if not text:
        return None
    i = text.find("{")
    while i != -1:
        depth = 0
        in_str = False
        esc = False
        for j in range(i, len(text)):
            ch = text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[i:j + 1])
                    except (json.JSONDecodeError, TypeError):
                        break
        i = text.find("{", i + 1)
    return None


def _strip_generic_tool_blocks(text: str) -> str:
    """从正文中剥离 <tool name="...">...</tool> 逃逸标签块（闭合可缺省）。"""
    if not text or "<" not in text or "name=" not in text:
        return text
    blocks = _iter_generic_tool_blocks(text)
    if not blocks:
        return text
    out = []
    last = 0
    for _name, _body, start, end in blocks:
        out.append(text[last:start])
        last = end
    out.append(text[last:])
    return "".join(out).strip()


def _parse_generic_tool_tags(response: str):
    """通用逃逸标签解析（Computer Use 解耦层，设计稿附录 D）。

    形态：<tool name="cua_observe">{"window_id": 1024}</tool>
    - 标签体为 JSON 对象（键值即 params）
    - 解析后与内建工具产出同构条目 {"llm_tool": name, "params": {...}}
    - 关闭 CU 时文本中不会出现该标签，本分支零影响

    Returns:
        (remaining_text, tools)；未命中返回 (response, [])
    """
    if not response or "<" not in response:
        return response, []
    if "name=" not in response:
        return response, []

    # 屏蔽容器工具正文：create/str_replace/bash 等正文里可能夹带示例文本
    # （例如给提示词补文档时写入的 CU 调用示例）。正文不是模型发起的调用，
    # 若不剔除，其中的逃逸标签会被当作真实工具调用（幻影调用现场）。
    masked = re.sub(
        r"<(create|str_replace|bash|done|todowrite)\b[^>]*>[\s\S]*?</\1>",
        "",
        response,
        flags=re.IGNORECASE,
    )
    if masked != response:
        response = masked
        if "name=" not in response:
            return response, []

    tools = []
    matched_spans = []
    for name_raw, body_raw, span_start, span_end in _iter_generic_tool_blocks(response):
        name = (name_raw or "").strip()
        body = (body_raw or "").strip()
        matched_spans.append((span_start, span_end))

        # 畸形嵌套 name 归一化（现场：name 里又嵌了一层 name=...）：取最后一个
        # 既是已知工具名的片段
        if name and ("name=" in name or '"' in name or "\\" in name):
            cand = re.findall(r'[A-Za-z_][\w-]*', name)
            picked = ""
            for c in reversed(cand):
                if c in _ALL_XML_TAGS or _is_known_tool_name(c):
                    picked = c
                    break
            name = picked or (cand[-1] if cand else name)
        name = name.split(".")[-1].strip()
        if not name:
            continue

        params = {}
        if body:
            parsed = None
            try:
                parsed = json.loads(body)
            except (json.JSONDecodeError, TypeError):
                # JSON 体畸形或尾部带多余文本（未闭合标签场景）：提取首个平衡 JSON 对象
                parsed = _extract_json_object(body)
            if isinstance(parsed, dict):
                params = parsed
            elif isinstance(parsed, str):
                params = {"value": parsed}
            else:
                # JSON 体畸形：保留原始文本，稍后按工具类型映射到正确参数名
                params = {"value": body}

        # 通用逃逸标签包裹内建工具名时，还原为内建工具的标准参数名，
        # 避免 bash 收到空 command（空命令被 BLOCKED，且签名相同触发熔断）
        if name in _ALL_XML_TAGS:
            if name == "bash" and "command" not in params:
                raw_cmd = params.get("value", body)
                raw_cmd = str(raw_cmd).strip()
                lt_close = chr(60) + "/tool" + chr(62)
                if raw_cmd.endswith(lt_close):
                    raw_cmd = raw_cmd[:-len(lt_close)].rstrip()
                params = {"command": raw_cmd}
            elif name == "done" and "message" not in params:
                params = {"message": params.get("value", body)}
            elif name in ("create", "todowrite", "str_replace") and "value" in params:
                params.setdefault("content", params.pop("value"))

        tools.append({"llm_tool": name, "params": params})

    if not tools:
        return response, []

    remaining = response
    for start, end in sorted(matched_spans, reverse=True):
        remaining = remaining[:start] + remaining[end:]
    remaining = remaining.strip()
    remaining = re.sub(r'\n{3,}', '\n\n', remaining)
    return remaining, tools


def parse_tools(response: str, reasoning_content: str = ""):
    """
    按顺序解析 AI 响应中的 XML 工具调用。
    返回: (剩余普通文本, 工具列表)

    所有容器工具（create / str_replace / bash / done）均使用嵌套感知解析器，
    正确处理内容中包含同名闭标签的情况。
    非容器工具（file_view / use_skill）为自闭合标签，使用正则匹配。

    解析层级（逐级降级）：
    1. strict：标准格式（双引号属性、自闭合/容器闭合规范）
    2. loose：单引号属性、无闭合 done 等轻度畸形
    3. lenient：引号未闭合 + 容器式误闭合的复合畸形（402 现场）
    4. reasoning_content 兜底：响应为空但思考内容中有工具标签

    lenient 无修复结果时返回 None，保留 strict 的 remaining（防止文本丢失）。
    """
    # 预处理：DSML 函数调用标记翻译为项目标准 XML 工具标签（wc-5 现场）
    response = _normalize_dsml_tool_markup(response)

    remaining, tools = _parse_tools_strict(response)

    # 兜底0：通用逃逸标签与内建工具同轮共存 → 合并（strict 只认内建标签）。
    # 现场：同一回复既输出了 <bash>...</bash> 又输了 <tool name="cua_click">...
    # 若不合并，会因 tools 非空跳过下方兜底 3.5，cua_* 逃逸工具被整段丢弃。
    if tools and response.strip() and "name=" in response:
        _g_rem, _g_tools = _parse_generic_tool_tags(response)
        if _g_tools:
            tools.extend(_g_tools)
            remaining = _strip_generic_tool_blocks(remaining)
            remaining = re.sub(r'\n{3,}', '\n\n', remaining)

    # 兜底1：严格解析无工具，对同一 response 尝试宽松解析（处理畸形标签）
    if not tools and response.strip():
        loose_rem, loose_tools = _parse_tools_loose(response)
        # 宽松解析找到了工具才采纳其结果；否则保留严格解析的 remaining（防止文本丢失）
        if loose_tools:
            remaining, tools = loose_rem, loose_tools

    # 兜底2：宽容解析（402 现场复合畸形：属性值引号未闭合 + 容器式误闭合）
    if not tools and response.strip():
        lenient_result = _parse_tools_lenient(response)
        if lenient_result is not None:
            remaining, tools = lenient_result

    # 兜底3：方括号标签修复（408 现场：LLM 误用 [bash]...[/bash] 方括号形态，
    # 工具从不执行且连环触发"既没有工具也没有 done"的追问）
    if not tools and response.strip():
        sq_result = _repair_square_bracket_tools(response)
        if sq_result is not None:
            remaining, tools = sq_result

    # 兜底3.5：提供者工具通用逃逸标签 <tool name="...">JSON</tool>（CU 解耦层）
    if not tools and response.strip():
        generic_rem, generic_tools = _parse_generic_tool_tags(response)
        if generic_tools:
            remaining, tools = generic_rem, generic_tools

    # 兜底4：仍无工具，且额外提供了 reasoning_content（某些 LLM 将所有内容放在思考中）
    if not tools and reasoning_content:
        loose_rem, loose_tools = _parse_tools_loose(reasoning_content)
        if loose_tools:
            remaining, tools = loose_rem, loose_tools
        else:
            lenient_result = _parse_tools_lenient(reasoning_content)
            if lenient_result is not None:
                remaining, tools = lenient_result

    return remaining, tools


def _find_str_replace_end(response: str, content_start: int, all_open_positions: list) -> tuple:
    """通过子标签 <old> 和 <new> 确定 str_replace 的闭合位置。

    避免 <old>/<new> 内容中的 </str_replace> 字符串导致外层
    _find_container_end 提前关闭。

    策略：
    1. 先用嵌套感知提取 <old>...</old> 子标签
    2. 再用嵌套感知提取 <new>...</new> 子标签
    3. 在 </new> 之后查找 </str_replace> 闭合标签

    Returns:
        (end_pos, is_unclosed)
        - end_pos: </str_replace> 之后的绝对位置（或软边界）
        - is_unclosed: 是否未闭合
    """
    close_tag = '</str_replace>'

    # 找到软边界（下一个工具的开标签或响应末尾）
    soft_boundary = len(response)
    for op in all_open_positions:
        if op > content_start:
            soft_boundary = op
            break

    search_region = response[content_start:soft_boundary]

    # 1. 查找 <old>...</old> 子标签
    old_content, old_end_rel, old_found = _extract_subtag_content(search_region, "old")

    if old_content is None or not old_found:
        # <old> 未找到或未闭合，回退到通用方法
        end_pos = _find_container_end(response, content_start, '<str_replace', close_tag)
        if end_pos == -1:
            return soft_boundary, True
        return end_pos, False

    # 2. 查找 <new>...</new> 子标签（在 </old> 之后）
    new_search_region = search_region[old_end_rel:]
    new_content, new_end_rel, new_found = _extract_subtag_content(new_search_region, "new")

    if new_content is None or not new_found:
        # 尝试简单正则兜底
        new_match = re.search(r'<new>(.*?)</new>', new_search_region, re.DOTALL)
        if new_match:
            new_end_rel = new_match.end()
        else:
            # 回退到通用方法
            end_pos = _find_container_end(response, content_start, '<str_replace', close_tag)
            if end_pos == -1:
                return soft_boundary, True
            return end_pos, False

    # 3. 在 new 子标签之后查找 str_replace 闭合标签
    after_new_abs = content_start + old_end_rel + new_end_rel
    close_pos = response.find(close_tag, after_new_abs)
    if close_pos == -1:
        return soft_boundary, True
    return close_pos + len(close_tag), False


def _find_markdown_code_ranges(text: str) -> list:
    """识别 Markdown 代码块和行内代码的范围，返回 (start, end) 列表。

    这些范围内的内容不应被解析为工具标签。
    与 _find_container_end 中的 Markdown 感知逻辑保持一致。
    """
    ranges = []
    pos = 0
    in_code_block = False
    code_block_start = 0
    in_inline_code = False
    inline_code_start = 0

    while pos < len(text):
        # 代码块检测（三反引号，可跨行）
        if pos + 3 <= len(text) and text[pos:pos + 3] == '```':
            if in_code_block:
                ranges.append((code_block_start, pos + 3))
                in_code_block = False
            else:
                if in_inline_code:
                    # 行内代码遇到三反引号，先结束行内代码
                    ranges.append((inline_code_start, pos))
                    in_inline_code = False
                in_code_block = True
                code_block_start = pos
            pos += 3
            continue

        # 行内代码检测（单反引号，不在代码块内时）
        if not in_code_block and text[pos] == '`':
            if in_inline_code:
                ranges.append((inline_code_start, pos + 1))
                in_inline_code = False
            else:
                in_inline_code = True
                inline_code_start = pos
            pos += 1
            continue

        # 行内代码遇到换行自动结束
        if in_inline_code and text[pos] in '\n\r':
            ranges.append((inline_code_start, pos))
            in_inline_code = False
            pos += 1
            continue

        pos += 1

    # 未闭合的代码块/行内代码，取到末尾
    if in_code_block:
        ranges.append((code_block_start, len(text)))
    if in_inline_code:
        ranges.append((inline_code_start, len(text)))

    return ranges


def _is_position_in_code(pos: int, code_ranges: list) -> bool:
    """检查位置是否在 Markdown 代码范围内。"""
    for start, end in code_ranges:
        if start <= pos < end:
            return True
    return False


def _iter_outside_code(pattern, text, flags=0):
    """代码块感知的宽松匹配迭代器。

    宽松解析（reasoning_content / 畸形标签兜底）此前不识别 Markdown 代码块，
    会把正文代码块中展示的标签文本误判为真实工具调用，导致幻影工具执行。
    strict 解析已有 _is_position_in_code 防护，本函数为 loose 解析补齐同等防护。
    """
    code_ranges = _find_markdown_code_ranges(text)
    for m in re.finditer(pattern, text, flags):
        if not _is_position_in_code(m.start(), code_ranges):
            yield m


def _parse_tools_strict(response: str):
    """严格模式解析 AI 响应中的 XML 工具调用。"""
    # 获取 Markdown 代码范围，用于过滤代码区域内的标签匹配
    code_ranges = _find_markdown_code_ranges(response)

    all_matches = []

    # === 非容器工具（自闭合标签）：正则匹配 ===
    # 属性顺序无关：先匹配整个属性串（任意属性名 + 双引号值），再从中提取具体属性。
    # 修复：LLM 交换属性顺序（如 max_results 在 query 之前）时原正则失配，
    # 导致工具被漏解析、标签文本被当作正文输出。
    non_container_patterns = {
        "file_view": re.compile(r'<file_view\s+(' + _ATTR_SEQ + r')/>'),
        "excel_view": re.compile(r'<excel_view\s+(' + _ATTR_SEQ + r')/>'),
        "use_skill": re.compile(r'<use_skill\s+(' + _ATTR_SEQ + r')/>'),
        "get_file_context": re.compile(r'<get_file_context\s+(' + _ATTR_SEQ + r')/>'),
        "AskUserQuestion": re.compile(r'<AskUserQuestion\s+(' + _ATTR_SEQ + r')/?>'),
        "web_search": re.compile(r'<web_search\s+(' + _ATTR_SEQ + r')/?>'),
        "web_fetch": re.compile(r'<web_fetch\s+(' + _ATTR_SEQ + r')/?>'),
        "view_image": re.compile(r'<view_image\s+(' + _ATTR_SEQ + r')/?>'),
        "image_generate": re.compile(r'<image_generate\s+(' + _ATTR_SEQ + r')/?>'),
        "video_generate": re.compile(r'<video_generate\s+(' + _ATTR_SEQ + r')/?>'),
        "video_info": re.compile(r'<video_info\s+(' + _ATTR_SEQ + r')/?>'),
        "video_grab": re.compile(r'<video_grab\s+(' + _ATTR_SEQ + r')/?>'),
    }
    for tool_name, pattern in non_container_patterns.items():
        for m in pattern.finditer(response):
            if _is_position_in_code(m.start(), code_ranges):
                continue
            all_matches.append((m.start(), m.end(), tool_name, m))

    # === 容器工具：嵌套感知解析 ===
    container_open_patterns = {
        "create": re.compile(r'<create\s+(' + _ATTR_SEQ + r')>'),
        "str_replace": re.compile(r'<str_replace\s+(' + _ATTR_SEQ + r')>'),
        "bash": re.compile(r'<bash>'),
        "done": re.compile(r'<done>'),
        "todowrite": re.compile(r'<todowrite>'),
    }

    # 收集所有工具的开标签位置（用于未闭合时的软边界）
    all_open_positions = []
    for _, pattern in non_container_patterns.items():
        for m in pattern.finditer(response):
            if not _is_position_in_code(m.start(), code_ranges):
                all_open_positions.append(m.start())
    for tool_name in _CONTAINER_TAGS:
        if tool_name in container_open_patterns:
            for m in container_open_patterns[tool_name].finditer(response):
                if not _is_position_in_code(m.start(), code_ranges):
                    all_open_positions.append(m.start())
    all_open_positions.sort()

    for tool_name in _CONTAINER_TAGS:
        open_pattern = container_open_patterns.get(tool_name)
        if open_pattern is None:
            continue
        close_tag = f'</{tool_name}>'
        open_prefix = f'<{tool_name}'

        for m in open_pattern.finditer(response):
            if _is_position_in_code(m.start(), code_ranges):
                continue
            content_start = m.end()

            if tool_name == "str_replace":
                # 特殊处理：通过 <old>/<new> 子标签定位闭合，避免内容中的
                # 闭标签字符串导致提前关闭
                end_pos, is_unclosed = _find_str_replace_end(
                    response, content_start, all_open_positions
                )
            else:
                end_pos = _find_container_end(response, content_start, open_prefix, close_tag)
                is_unclosed = (end_pos == -1)

            if is_unclosed:
                soft_boundary = len(response)
                for op in all_open_positions:
                    if op > content_start:
                        soft_boundary = op
                        break
                content = response[content_start:soft_boundary]
                match_end = soft_boundary
            else:
                content = response[content_start:end_pos - len(close_tag)]
                match_end = end_pos

            all_matches.append((m.start(), match_end, tool_name, {
                "match": m,
                "content": content,
                "is_unclosed": is_unclosed,
            }))

    # 按位置排序
    all_matches.sort(key=lambda x: x[0])

    # 识别容器块范围
    container_ranges = []
    for start, end, tool_name, _m in all_matches:
        if tool_name in _CONTAINER_TAGS:
            container_ranges.append((start, end))

    def _is_inside_container(pos: int) -> bool:
        for cs, ce in container_ranges:
            if cs < pos < ce:
                return True
        return False

    return _build_result(response, all_matches, _is_inside_container)


def _build_result(response: str, all_matches: list, _is_inside_container):
    """将匹配结果构建为 (remaining_text, tools_list)。"""
    tools = []
    remaining_parts = []
    last_end = 0

    for start, end, tool_name, m in all_matches:
        if _is_inside_container(start):
            continue

        if start > last_end:
            remaining_parts.append(response[last_end:start])

        if tool_name == "file_view":
            attrs = m.group(1)  # 属性顺序无关匹配，属性串整体在 group(1)
            params = {"path": _extract_attr(attrs, "path") or ""}
            limit_match = re.search(r'limit="(\d+)"', attrs)
            offset_match = re.search(r'offset="(\d+)"', attrs)
            if limit_match:
                params["limit"] = int(limit_match.group(1))
            if offset_match:
                params["offset"] = int(offset_match.group(1))
            tools.append({"llm_tool": "file_view", "params": params})

        elif tool_name == "excel_view":
            attrs = m.group(1)
            params = {"path": _extract_attr(attrs, "path") or ""}
            # 可选属性
            sheet_match = re.search(r'sheet="([^"]*)"', attrs)
            start_row_match = re.search(r'start_row="(\d+)"', attrs)
            end_row_match = re.search(r'end_row="(\d+)"', attrs)
            start_col_match = re.search(r'start_col="(\d+)"', attrs)
            end_col_match = re.search(r'end_col="(\d+)"', attrs)
            if sheet_match:
                params["sheet"] = sheet_match.group(1)
            if start_row_match:
                params["start_row"] = int(start_row_match.group(1))
            if end_row_match:
                params["end_row"] = int(end_row_match.group(1))
            if start_col_match:
                params["start_col"] = int(start_col_match.group(1))
            if end_col_match:
                params["end_col"] = int(end_col_match.group(1))
            tools.append({"llm_tool": "excel_view", "params": params})

        elif tool_name == "create":
            info = m
            attrs = info["match"].group(1)
            content = info["content"]
            if content.startswith('\n'):
                content = content[1:]
            if content.endswith('\n'):
                content = content[:-1]
            tools.append({
                "llm_tool": "create",
                "params": {
                    "path": _extract_attr(attrs, "path") or "",
                    "content": content,
                    "summary": _extract_attr(attrs, "summary") or "",
                    "_is_unclosed": info["is_unclosed"],
                }
            })

        elif tool_name == "str_replace":
            info = m
            if info["is_unclosed"]:
                block = info["match"].group(0) + info["content"]
            else:
                block = info["match"].group(0) + info["content"] + f'</{tool_name}>'
            tool = _parse_str_replace_block(block)
            if tool:
                if "error" in tool:
                    # old/new 标签匹配失败：转为 error_tool，后续由 execute_code_tool 返回报错提示给 LLM
                    tools.append({
                        "llm_tool": "str_replace",
                        "params": {
                            "path": tool["params"]["path"],
                            "summary": tool["params"].get("summary", ""),
                            "_error": tool["error"]
                        }
                    })
                else:
                    if info["is_unclosed"]:
                        tool["params"]["_is_unclosed"] = True
                    tools.append(tool)

        elif tool_name == "bash":
            info = m
            content = info["content"].strip()
            tools.append({"llm_tool": "bash", "params": {"command": content, "_is_unclosed": info["is_unclosed"]}})

        elif tool_name == "todowrite":
            info = m
            content = info["content"]
            tools.append({"llm_tool": "todowrite", "params": {"content": content, "_is_unclosed": info["is_unclosed"]}})

        elif tool_name == "done":
            info = m
            content = info["content"].strip()
            # 幻影 done 防护（408 现场）：正文复述提示词/文档中的 <done> 字面
            # 示例时（如"请输出 <done> 结束本轮"），紧跟标签的标点开头内容是
            # 引文而非真实任务总结。还原为正文展示，避免误判任务完成。
            if content and content[0] in "。，！？；：、,.!?;:":
                remaining_parts.append(response[start:end])
            else:
                tools.append({"llm_tool": "done", "params": {"message": content, "_is_unclosed": info["is_unclosed"]}})

        elif tool_name == "use_skill":
            tools.append({"llm_tool": "use_skill", "params": {"name": _extract_attr(m.group(1), "name") or ""}})

        elif tool_name == "get_file_context":
            attrs = m.group(1)
            path = _extract_attr(attrs, "path") or ""
            intent = _extract_attr(attrs, "intent") or ""
            tools.append({"llm_tool": "get_file_context", "params": {"path": path, "intent": intent}})

        elif tool_name == "AskUserQuestion":
            attrs = m.group(1)
            question = _extract_attr(attrs, "question") or ""
            choices_raw = _extract_attr(attrs, "choices")
            choices = choices_raw.split(",") if choices_raw else None
            tools.append({"llm_tool": "AskUserQuestion", "params": {"question": question, "choices": choices}})

        elif tool_name == "web_search":
            attrs = m.group(1)
            params = {"query": _extract_attr(attrs, "query") or ""}
            mr = re.search(r'max_results="(\d+)"', attrs)
            if mr:
                params["max_results"] = int(mr.group(1))
            tools.append({"llm_tool": "web_search", "params": params})

        elif tool_name == "web_fetch":
            attrs = m.group(1)
            tools.append({"llm_tool": "web_fetch",
                          "params": {"url": _extract_attr(attrs, "url") or ""}})

        elif tool_name == "view_image":
            # 视觉重看工具（multimodal_spec 6.2）：path 必填，region/focus 可选
            attrs = m.group(1)
            params = {"path": _extract_attr(attrs, "path") or ""}
            for k in ("region", "focus"):
                v = _extract_attr(attrs, k)
                if v:
                    params[k] = v
            tools.append({"llm_tool": "view_image", "params": params})

        elif tool_name == "image_generate":
            attrs = m.group(1)
            params = {"prompt": _extract_attr(attrs, "prompt") or ""}
            for k in ("aspect_ratio", "area", "size", "output_format", "output_path"):
                v = _extract_attr(attrs, k)
                if v:
                    params[k] = v
            n_val = _extract_attr(attrs, "n")
            if n_val and n_val.isdigit():
                params["n"] = int(n_val)
            tools.append({"llm_tool": "image_generate", "params": params})

        elif tool_name == "video_generate":
            attrs = m.group(1)
            params = {}
            for k in ("prompt", "image", "resolution", "ratio", "output_path"):
                v = _extract_attr(attrs, k)
                if v:
                    params[k] = v
            for k in ("duration", "generate_audio"):
                v = _extract_attr(attrs, k)
                if v:
                    try:
                        params[k] = int(v) if k == "duration" else v.lower() in ("true", "1", "yes")
                    except (TypeError, ValueError):
                        pass
            tools.append({"llm_tool": "video_generate", "params": params})

        elif tool_name == "video_info":
            attrs = m.group(1)
            tools.append({"llm_tool": "video_info",
                          "params": {"path": _extract_attr(attrs, "path") or ""}})

        elif tool_name == "video_grab":
            attrs = m.group(1)
            params = {"path": _extract_attr(attrs, "path") or ""}
            for k in ("t", "t1", "t2", "region", "detail"):
                v = _extract_attr(attrs, k)
                if v:
                    params[k] = v
            tools.append({"llm_tool": "video_grab", "params": params})

        last_end = end

    if last_end < len(response):
        remaining_parts.append(response[last_end:])

    remaining = "".join(remaining_parts).strip()
    remaining = re.sub(r'\n{3,}', '\n\n', remaining)

    return remaining, tools


def _parse_tools_loose(text: str):
    """
    对 reasoning_content 进行宽松工具标签匹配。
    容忍单引号、无闭合 done/容器标签等 LLM 思考过程中产生的畸形格式。

    支持的标签（宽松版）：
    - <create path='...' summary='...'/>  自闭合或容器两种形态
    - <file_view path='...'/>
    - <done>...</done> 或裸 <done>（无闭合）
    - <bash>...</bash>
    - <str_replace path='...' summary='...'>...</str_replace>
    - <use_skill name='...'/>
    """
    tools = []

    # 1. 自闭合 file_view（单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<file_view\s+(" + _ATTR_SEQ_LOOSE + r")/>", text):
        attrs = m.group(1)
        params = {"path": _extract_attr_loose(attrs, "path") or ""}
        limit_match = re.search(r'limit=["\'](\d+)["\']', attrs)
        offset_match = re.search(r'offset=["\'](\d+)["\']', attrs)
        if limit_match:
            params["limit"] = int(limit_match.group(1))
        if offset_match:
            params["offset"] = int(offset_match.group(1))
        tools.append({"llm_tool": "file_view", "params": params})

    # 2. 自闭合 excel_view（单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<excel_view\s+(" + _ATTR_SEQ_LOOSE + r")/>", text):
        attrs = m.group(1)
        params = {"path": _extract_attr_loose(attrs, "path") or ""}
        sheet_match = re.search(r"sheet=['\"]([^'\"]*)['\"]", attrs)
        start_row_match = re.search(r'start_row=["\'](\d+)["\']', attrs)
        end_row_match = re.search(r'end_row=["\'](\d+)["\']', attrs)
        start_col_match = re.search(r'start_col=["\'](\d+)["\']', attrs)
        end_col_match = re.search(r'end_col=["\'](\d+)["\']', attrs)
        if sheet_match:
            params["sheet"] = sheet_match.group(1)
        if start_row_match:
            params["start_row"] = int(start_row_match.group(1))
        if end_row_match:
            params["end_row"] = int(end_row_match.group(1))
        if start_col_match:
            params["start_col"] = int(start_col_match.group(1))
        if end_col_match:
            params["end_col"] = int(end_col_match.group(1))
        tools.append({"llm_tool": "excel_view", "params": params})

    # 3. 自闭合 create（单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<create\s+(" + _ATTR_SEQ_LOOSE + r")/>", text):
        attrs = m.group(1)
        summary_match = re.search(r"summary=['\"]([^'\"]*)['\"]", attrs)
        tools.append({
            "llm_tool": "create",
            "params": {
                "path": _extract_attr_loose(attrs, "path") or "",
                "content": "",
                "summary": summary_match.group(1) if summary_match else "",
            }
        })

    # 3.5 done（可无闭合）
    for m in _iter_outside_code(r"<done>(.*?)(?:</done>|$)", text):
        content = m.group(1).strip()
        tools.append({"llm_tool": "done", "params": {"message": content}})

    # 4. bash
    for m in _iter_outside_code(r"<bash>(.*?)</bash>", text, re.DOTALL):
        tools.append({"llm_tool": "bash", "params": {"command": m.group(1).strip()}})

    # 5. use_skill（单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<use_skill\s+(" + _ATTR_SEQ_LOOSE + r")/>", text):
        tools.append({"llm_tool": "use_skill", "params": {"name": _extract_attr_loose(m.group(1), "name") or ""}})

    # 5.5 get_file_context（单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<get_file_context\s+(" + _ATTR_SEQ_LOOSE + r")/>", text):
        attrs = m.group(1)
        tools.append({
            "llm_tool": "get_file_context",
            "params": {
                "path": _extract_attr_loose(attrs, "path") or "",
                "intent": _extract_attr_loose(attrs, "intent") or "",
            }
        })

    # 5.6 web_search（单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<web_search\s+(" + _ATTR_SEQ_LOOSE + r")/?>", text):
        attrs = m.group(1)
        params = {"query": _extract_attr_loose(attrs, "query") or ""}
        mr = re.search(r'max_results=["\'](\d+)["\']', attrs)
        if mr:
            params["max_results"] = int(mr.group(1))
        tools.append({"llm_tool": "web_search", "params": params})

    # 5.6.1 web_fetch（单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<web_fetch\s+(" + _ATTR_SEQ_LOOSE + r")/?>", text):
        attrs = m.group(1)
        tools.append({"llm_tool": "web_fetch",
                      "params": {"url": _extract_attr_loose(attrs, "url") or ""}})

    # 5.7 view_image（单/双引号，属性顺序无关，multimodal_spec 6.2）
    for m in _iter_outside_code(r"<view_image\s+(" + _ATTR_SEQ_LOOSE + r")/?>", text):
        attrs = m.group(1)
        params = {"path": _extract_attr_loose(attrs, "path") or ""}
        for k in ("region", "focus"):
            v = _extract_attr_loose(attrs, k)
            if v:
                params[k] = v
        tools.append({"llm_tool": "view_image", "params": params})

    # 5.8 image_generate（生图工具，单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<image_generate\s+(" + _ATTR_SEQ_LOOSE + r")/?>", text):
        attrs = m.group(1)
        params = {"prompt": _extract_attr_loose(attrs, "prompt") or ""}
        for k in ("aspect_ratio", "area", "size", "output_format", "output_path"):
            v = _extract_attr_loose(attrs, k)
            if v:
                params[k] = v
        n_val = _extract_attr_loose(attrs, "n")
        if n_val and str(n_val).isdigit():
            params["n"] = int(n_val)
        tools.append({"llm_tool": "image_generate", "params": params})

    # 5.9 video_generate（生视频工具，单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<video_generate\s+(" + _ATTR_SEQ_LOOSE + r")/?>", text):
        attrs = m.group(1)
        params = {}
        for k in ("prompt", "image", "resolution", "ratio", "output_path"):
            v = _extract_attr_loose(attrs, k)
            if v:
                params[k] = v
        dur = _extract_attr_loose(attrs, "duration")
        if dur and str(dur).isdigit():
            params["duration"] = int(dur)
        ga = _extract_attr_loose(attrs, "generate_audio")
        if ga:
            params["generate_audio"] = str(ga).lower() in ("true", "1", "yes")
        tools.append({"llm_tool": "video_generate", "params": params})

    # 5.10 video_info / video_grab（单/双引号，属性顺序无关）
    for m in _iter_outside_code(r"<video_info\s+(" + _ATTR_SEQ_LOOSE + r")/?>", text):
        attrs = m.group(1)
        tools.append({"llm_tool": "video_info",
                      "params": {"path": _extract_attr_loose(attrs, "path") or ""}})
    for m in _iter_outside_code(r"<video_grab\s+(" + _ATTR_SEQ_LOOSE + r")/?>", text):
        attrs = m.group(1)
        params = {"path": _extract_attr_loose(attrs, "path") or ""}
        for k in ("t", "t1", "t2", "region", "detail"):
            v = _extract_attr_loose(attrs, k)
            if v:
                params[k] = v
        tools.append({"llm_tool": "video_grab", "params": params})

    # 6. str_replace 容器（单/双引号，属性顺序无关）
    for m in _iter_outside_code(
        r"<str_replace\s+(" + _ATTR_SEQ_LOOSE + r")>(.*?)</str_replace>",
        text, re.DOTALL
    ):
        attrs = m.group(1)
        path = _extract_attr_loose(attrs, "path") or ""
        summary = _extract_attr_loose(attrs, "summary") or ""
        body = m.group(2)

        # 尝试提取 old/new 子标签
        old_content = ""
        new_content = ""
        old_match = re.search(r"<old>(.*?)</old>", body, re.DOTALL)
        new_match = re.search(r"<new>(.*?)</new>", body, re.DOTALL)
        if old_match:
            old_content = _final_clean_xml_tags(old_match.group(1))
        if new_match:
            new_content = _final_clean_xml_tags(new_match.group(1))

        tools.append({
            "llm_tool": "str_replace",
            "params": {
                "path": path,
                "old": old_content,
                "new": new_content,
                "summary": summary,
            }
        })

    return "", tools


code_output_root = global_cfg.base_path.code_output_root
spec_root = global_cfg.base_path.spec_root

# 媒体扩展名守卫默认清单（config media.handlers 不可用时兜底，F3）
_DEFAULT_MEDIA_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")


def _media_extensions() -> set:
    """从配置收集已启用媒体的扩展名（小写、含点号）。

    配置缺失或解析异常时回退到默认图像扩展名清单——无论视觉链路是否可用，
    file_view 都不应把二进制媒体文件当文本读进上下文。
    视频/音频扩展名（video.extensions / video.audio_extensions）同样纳入拦截：
    file_view 读视频/音频只会得到二进制乱码，必须走视频管线或 video_info/video_grab。
    """
    exts = set()
    try:
        video_cfg = getattr(global_cfg, "video", None)
        if video_cfg is not None and bool(getattr(video_cfg, "enabled", True)):
            for key in ("extensions", "audio_extensions"):
                for e in getattr(video_cfg, key, None) or []:
                    s = str(e).strip().lower()
                    if s:
                        exts.add(s if s.startswith(".") else "." + s)
    except Exception as e:
        logger.warning(f"视频/音频扩展名配置解析失败: {e}")
    try:
        media_cfg = getattr(global_cfg, "media", None)
        handlers = getattr(media_cfg, "handlers", None)
        if handlers is not None:
            if isinstance(handlers, dict):
                handler_items = handlers.values()
            else:
                handler_items = vars(handlers).values()
            for handler in handler_items:
                if not getattr(handler, "enabled", False):
                    continue
                for e in getattr(handler, "extensions", None) or []:
                    e = str(e).strip().lower()
                    if e:
                        exts.add(e if e.startswith(".") else "." + e)
    except Exception as e:
        logger.warning(f"媒体扩展名配置解析失败，使用默认清单: {e}")
    return exts or set(_DEFAULT_MEDIA_EXTS)

# 删除类命令关键字（project_root 沙箱守卫用）
_BASH_DELETE_CMD_RE = re.compile(
    r'\b(del|erase|rmdir|rd|rm|Remove-Item)\b', re.IGNORECASE
)


# 越界操作询问的语义判断词表
_CONFIRM_NEG_WORDS = ("拒绝", "不允许", "不行", "不可以", "不好", "不要", "取消", "禁止", "别")
_CONFIRM_NEG_EXACT = ("no", "n", "cancel", "stop", "abort")
_CONFIRM_POS_WORDS = ("允许", "确认", "同意", "可以", "继续", "执行", "好的", "好", "行")
_CONFIRM_POS_EXACT = ("yes", "y", "ok", "okay", "go", "continue", "confirm", "allow")

# "以后该目录都允许"（永久放行该目录）语义判断词表
_CONFIRM_ALWAYS_WORDS = ("以后", "都允许", "永久", "总是", "记住", "所有", "always")


def _user_confirmed_outside_root(answer_text: str) -> bool:
    """判断用户对越界操作询问的回答是否为确认放行。

    否定词优先匹配（防止"不允许"被"允许"误判为确认）；
    无否定词时匹配肯定词；均未命中时保守判定为拒绝。
    """
    text = (answer_text or "").strip()
    if not text:
        return False
    if any(w in text for w in _CONFIRM_NEG_WORDS):
        return False
    if text.lower() in _CONFIRM_NEG_EXACT:
        return False
    if any(w in text for w in _CONFIRM_POS_WORDS):
        return True
    if text.lower() in _CONFIRM_POS_EXACT:
        return True
    return False


def _user_always_allow_outside_root(answer_text: str) -> bool:
    """判断用户回答是否为"以后该目录都允许"（永久放行该目录）。

    否定词优先匹配（防止"以后都不要"被误判为永久放行）；
    未命中永久放行词时返回 False，交由单次确认逻辑继续判断。
    """
    text = (answer_text or "").strip()
    if not text:
        return False
    if any(w in text for w in _CONFIRM_NEG_WORDS):
        return False
    if text.lower() in _CONFIRM_NEG_EXACT:
        return False
    if any(w in text for w in _CONFIRM_ALWAYS_WORDS):
        return True
    return False


def _is_in_workspace(path_str: str) -> bool:
    """判断路径是否位于已设置的工作区（workspace）目录之下。

    工作区是与编码项目目录（project_root）并列的合法产出目录，
    其内的写入/删除操作直接放行，无需用户确认。
    未设置 workspace 时返回 False（保守判定）。
    """
    from wdclaude.paths import paths as _paths

    raw = str(path_str or "").strip()
    if not raw:
        return False
    try:
        ws = _paths.workspace
        target = Path(raw)
        if not target.is_absolute():
            target = ws / target
        return target.resolve().is_relative_to(ws.resolve())
    except (OSError, ValueError):
        return False


def _confirm_outside_root(action_desc: str, target_desc: str, allow_path: str = "") -> tuple[bool, str]:
    """路径不在 project_root 之下时，弹出 AskUserQuestion 询问用户是否放行。

    Args:
        action_desc: 操作描述（如"创建/修改代码文件"、"执行删除类命令"）
        target_desc: 目标路径或命令文本
        allow_path: 可选的目标路径。提供时询问增加第三选项"以后该目录都允许"
            （将该路径所在目录加入永久允许列表，跨会话持久化，
            后续该目录下的越界操作直接放行、不再询问）

    Returns:
        (confirmed, note): confirmed=True 表示用户确认放行，note 为附加到
        工具结果的确认备注；confirmed=False 表示用户拒绝（或无法识别回答）
    """
    root = project_root_mgr.project_root
    root_desc = str(root) if root is not None else "未设置（尚未执行 /init）"

    # 局部导入避免循环依赖
    from wdclaude.tools.ask_user_question import ask_user_question
    question = (
        f"AI 请求{action_desc}，目标不在 project_root 之下：\n"
        f"  目标：{target_desc}\n"
        f"  project_root：{root_desc}\n"
        f"是否允许本次操作？"
    )
    choices = ["允许", "拒绝"]
    if allow_path:
        choices.append("以后该目录都允许")
    try:
        answer = ask_user_question(question=question, choices=choices)
    except Exception as e:
        logger.warning(f"越界操作确认询问失败，保守拒绝: {e}")
        return False, ""
    answer_text = answer.get("content", "") if isinstance(answer, dict) else ""
    if "[USER_ANSWER]" in answer_text:
        answer_text = answer_text.split("[USER_ANSWER]", 1)[1].strip()

    # 选项3：以后该目录都允许 → 放行本次，并将目录加入永久允许列表（跨会话生效）
    # 必须先于单次确认判断："以后该目录都允许"包含"允许"等肯定词
    if allow_path and _user_always_allow_outside_root(answer_text):
        added_dir = project_root_mgr.add_allowed_root(allow_path)
        if added_dir:
            note = (
                f"[用户确认] 用户已允许在 project_root 之外{action_desc}，"
                f"并已将目录 {added_dir} 加入永久允许列表"
                f"（后续该目录下的操作不再询问）：{target_desc}"
            )
        else:
            note = f"[用户确认] 用户已允许在 project_root 之外{action_desc}：{target_desc}"
        return True, note
    if _user_confirmed_outside_root(answer_text):
        note = f"[用户确认] 用户已允许在 project_root 之外{action_desc}：{target_desc}"
        return True, note
    return False, ""


def _guard_code_write_path(path_str: str) -> tuple[str | None, str]:
    """project_root 沙箱守卫：检查代码写入路径。

    路径不在 project_root 之下时不再直接拒绝，而是询问用户确认：
    - 用户选择"允许" → 放行本次写入，并在结果中附注用户确认信息
    - 用户选择"以后该目录都允许" → 放行本次写入，并将该路径所在目录
      加入永久允许列表（跨会话持久化）
    - 用户拒绝 → 返回拒绝原因，阻止写入
    - 路径位于用户永久允许目录列表中 → 直接放行（不再询问）

    Returns:
        (deny_reason, note)：
        - deny_reason 非 None → 拒绝写入，文本为拒绝原因
        - deny_reason 为 None 且 note 非空 → 放行，note 为用户确认备注
        - 两者均为空 → 路径位于 project_root 之下，正常放行
    """
    allowed, _reason = project_root_mgr.check_path_allowed(path_str)
    if allowed:
        return None, ""

    # 工作区（workspace）是与编码项目目录并列的合法产出目录：直接放行，不再询问
    if _is_in_workspace(path_str):
        return None, ""

    # 用户永久允许目录（"以后该目录都允许"）→ 直接放行，不再询问
    if project_root_mgr.is_path_in_allowed_roots(path_str):
        return None, "[沙箱] 路径位于用户永久允许的目录列表中，已直接放行。"

    confirmed, note = _confirm_outside_root(
        "创建/修改代码文件", path_str, allow_path=path_str
    )
    if confirmed:
        return None, note

    root = project_root_mgr.project_root
    root_desc = str(root) if root is not None else "未设置（尚未执行 /init）"
    return (
        f"[BLOCKED] 用户拒绝在 project_root 之外写入：{path_str}\n"
        f"project_root：{root_desc}。请改为在 project_root 之内操作，"
        f"或与用户沟通确认后再试。"
    ), ""


def _write_root() -> str:
    """代码写入根目录：project_root 已设置时为 project_root（相对路径默认落在其下），
    否则为临时输出目录（此情形下写入前会经 _guard_code_write_path 询问用户确认）。

    注意：临时输出目录随 workspace 设置变化，必须动态取，不能在模块导入时冻结。
    """
    if project_root_mgr.project_root is not None:
        return str(project_root_mgr.project_root)
    from wdclaude.paths import paths as _paths

    return str(_paths.code_output_dir)


def _guard_bash_delete(command: str) -> tuple[str | None, str]:
    """删除类 bash 命令的 project_root 沙箱守卫。

    - 非删除类命令 → 直接放行
    - project_root 为空或命令中的绝对路径越界 → 询问用户确认：
      用户确认则放行（结果附注确认信息），拒绝则阻断；
      选择"以后该目录都允许"时将路径所在目录加入永久允许列表（跨会话持久化）
    - 命令中的绝对路径全部位于用户永久允许目录 → 直接放行（不再询问）

    Returns:
        (deny_reason, note)：语义同 _guard_code_write_path
    """
    if not _BASH_DELETE_CMD_RE.search(command):
        return None, ""

    root = project_root_mgr.project_root
    if root is None:
        cmd_paths = re.findall(r'[A-Za-z]:[\\/][^\s"\',;|&<>()]+', command)
        # 命令中所有绝对路径均位于工作区或永久允许目录 → 直接放行
        if cmd_paths and all(
                _is_in_workspace(p) or project_root_mgr.is_path_in_allowed_roots(p)
                for p in cmd_paths):
            return None, "[沙箱] 删除命令目标均位于工作区或用户永久允许的目录内，已直接放行。"
        confirmed, note = _confirm_outside_root(
            "执行删除类命令（当前未设置 project_root）", command,
            allow_path=cmd_paths[0] if cmd_paths else "",
        )
        if confirmed:
            return None, note
        return (
            "[BLOCKED] 检测到删除类命令（del/rmdir/rm 等），当前未设置 project_root"
            "（尚未执行 /init），且用户拒绝执行。"
            "请先执行 /init 设置 project_root。"
        ), ""

    # project_root 已设置：检查命令中的绝对路径是否越界
    for m in re.finditer(r'[A-Za-z]:[\\/][^\s"\',;|&<>()]+', command):
        try:
            Path(m.group(0)).resolve().relative_to(root)
        except ValueError:
            # 工作区内的路径属合法产出目录 → 跳过，不再询问
            if _is_in_workspace(m.group(0)):
                continue
            # 该越界路径位于用户永久允许目录 → 跳过，不再询问
            if project_root_mgr.is_path_in_allowed_roots(m.group(0)):
                continue
            confirmed, note = _confirm_outside_root(
                "执行删除类命令（路径越界）", m.group(0), allow_path=m.group(0)
            )
            if confirmed:
                return None, note
            return (
                f"[BLOCKED] 删除类命令中的路径 {m.group(0)} 不在 project_root ({root}) 之下，"
                f"用户拒绝执行。删除操作只能位于 project_root 之内，或经用户确认。"
            ), ""
    return None, ""


# ===== web_search / web_fetch display 双通道接线（spec 10.2，Q1）=====
# display 渲染回调由 CLI 层注册（mycli 启动时调用 set_web_display_callback），
# 引擎不直接 import cli_print，保持架构契约。回调签名：fn(display: dict)
_web_display_callback = None


def set_web_display_callback(fn):
    """注册 web_search / web_fetch 的 display 渲染回调（Rich 面板渲染函数）。"""
    global _web_display_callback
    _web_display_callback = fn


def is_web_display_registered() -> bool:
    """display 渲染回调是否已注册（CLI 未注册时 print_tool_result 回退首行摘要）。"""
    return _web_display_callback is not None


def _dispatch_web_display(display: dict):
    """将 display 结构交给已注册的渲染回调；回调失败不影响工具结果注入。"""
    if not isinstance(display, dict):
        return
    try:
        if _web_display_callback is not None:
            _web_display_callback(display)
    except Exception as e:
        logger.warning(f"web display 渲染回调失败: {e}")


def execute_code_tool(tool):
    """
    执行工具列表，返回 API 消息格式（供下一轮对话使用）。
    每个结果包装为 {"role": "user", "content": "[llm_tool] 结果..."}
    在系统提示词里，强制要求 LLM 输出绝对路径，所以 file_view(code_output_root, p["path"]) 中的 code_output_root，已经没有意义了
    """

    name = tool["llm_tool"]
    p = tool["params"]

    '''
    这里的根目录已经没意义了，因为已经要求 LLM 的回复，肯定是绝对路径
    如果 LLM 没有遵守指令，回复的是相对路径，出现错误，那就错吧
    '''
    if name == "file_view":
        # file_view 内部已经做了 _is_invalid_path 检测，这里再做一层目录截断和大文件截断
        raw_path = p.get("path", "")
        # ===== 媒体扩展名守卫（PNG 读取事故 RC4）：图片等媒体文件禁止当文本读取 =====
        _ext = Path(raw_path).suffix.lower()
        if _ext and _ext in _media_extensions():
            if _ext in (".mp4", ".mkv", ".webm", ".mov"):
                result = (
                    f"[BLOCKED] {raw_path} 是视频文件（扩展名 {_ext}），file_view 只能读取文本文件。"
                    f"请直接用视频文件路径作为输入交给视频管线，或用 "
                    f'<video_info path="{raw_path}"/> 查看证据清单、'
                    f'<video_grab path="{raw_path}" t="12.9"/> 取指定时刻的画面帧。'
                )
            elif _ext in (".wav", ".mp3", ".m4a", ".flac", ".ogg"):
                result = (
                    f"[BLOCKED] {raw_path} 是音频文件（扩展名 {_ext}），file_view 只能读取文本文件。"
                    f"音频由语音识别管线处理，请直接把路径作为输入交给系统。"
                )
            else:
                result = (
                    f"[BLOCKED] {raw_path} 是媒体文件（扩展名 {_ext}），file_view 只能读取文本文件，"
                    f"直接读取只会得到二进制乱码。请改用视觉工具阅读图片内容："
                    f'<view_image path="{raw_path}"/>'
                )
        else:
            result = file_view(spec_root, raw_path,
                               limit=p.get("limit"),
                               offset=p.get("offset"))
        # 如果返回的是目录列表且行数过多，截断并附加警告，防止 LLM 因巨量上下文产生幻觉
        if result and not result.startswith("错误") and not result.startswith("[BLOCKED]") and not result.startswith(
                "[ERROR]"):
            lines = result.split("\n")
            # 目录列表截断
            if len(lines) > 30 and all(line.startswith("[DIR]") or line.startswith("[FILE]") for line in lines):
                result = "\n".join(
                    lines[:30]) + f"\n...（共 {len(lines)} 项，已截断前 30 项。请使用更精确的路径或 limit 参数缩小范围）"
            # 文件内容截断：超过 10000 行时截断，防止大文件耗尽 token
            elif len(lines) > 10000:
                result = "\n".join(
                    lines[:10000]) + f"\n...（文件共 {len(lines)} 行，已截断前 10000 行。请使用 limit/offset 参数分段读取剩余内容）"

    elif name == "create":
        # 写入前最终清理：确保内容中不含任何 XML 工具标签泄露
        cleaned_content = _final_clean_xml_tags(p["content"])
        if cleaned_content != p["content"]:
            p["content"] = cleaned_content
            tool["params"]["content"] = cleaned_content

        # ===== project_root 沙箱守卫（越界时询问用户确认）=====
        guard_denied, guard_note = _guard_code_write_path(p["path"])
        if guard_denied:
            result = guard_denied
        else:
            # 写入文件（写入根 = project_root，相对路径默认落在 project_root 之下）
            result_detail = file_create(_write_root(), p["path"], p["content"])

            # 提取summary
            summary = p.get("summary", "")
            if summary and summary.strip():
                if len(summary) > 50:
                    summary = summary[:47] + "..."
                result = f"文件已创建：{p['path']}，摘要：{summary}"
            else:
                match = re.search(r'\((\d+) 字符\)', result_detail)
                size = match.group(1) if match else str(len(p["content"]))
                result = f"已创建 {p['path']}（{size} 字符）"
            if guard_note:
                result = f"{result}\n{guard_note}"

    elif name == "str_replace":
        # 标签匹配错误：直接返回报错提示，不执行文件替换
        if p.get("_error"):
            error_msg = p["_error"]
            path = p.get("path", "未知路径")
            result = (
                f"[ERROR] str_replace 解析失败：[path] = {path}, [error] = {error_msg}\n"
                f"请修正 XML 格式后重新输出 str_replace 工具调用。"
            )
        else:
            # ===== project_root 沙箱守卫（越界时询问用户确认）=====
            guard_denied, guard_note = _guard_code_write_path(p["path"])
            if guard_denied:
                result = guard_denied
            else:
                result_detail = file_str_replace(_write_root(), p["path"], p["old"], p["new"])
                summary = p.get("summary", "")
                if summary and summary.strip():
                    if len(summary) > 50:
                        summary = summary[:47] + "..."
                    result = f"文件已修改：{p['path']}，摘要：{summary}"
                else:
                    if result_detail.startswith("已修改"):
                        old_len = len(p["old"])
                        new_len = len(p["new"])
                        result = f"文件已修改：{p['path']}，替换了 1 处（{old_len} → {new_len} 字符）"
                    else:
                        result = result_detail
                if guard_note:
                    result = f"{result}\n{guard_note}"

    elif name == "excel_view":
        from wdclaude.utility.excel_view import view_excel
        file_path = p.get("path", "")
        sheet_name = p.get("sheet", "")
        start_row = p.get("start_row")
        end_row = p.get("end_row")
        start_col = p.get("start_col")
        end_col = p.get("end_col")

        excel_output = view_excel(
            file_path=file_path,
            sheet_name=sheet_name,
            start_row=start_row,
            end_row=end_row,
            start_col=start_col,
            end_col=end_col,
        )

        # 错误/空表直接返回
        if excel_output.startswith("[错误]") or excel_output.startswith("[空表]") or excel_output.startswith("[范围无效]") or excel_output.startswith("[空范围]"):
            result = excel_output
        else:
            lines = excel_output.split("\n")
            data_lines = lines[2:] if len(lines) > 2 else []
            row_count = len(data_lines)
            if lines:
                col_count = lines[0].count("|") - 1
            else:
                col_count = 0
            range_info = []
            if start_row or end_row or start_col or end_col:
                range_info.append(f"范围: 行{start_row or 1}~{end_row or '末'} 列{start_col or 1}~{end_col or '末'}")
            range_str = f" ({'; '.join(range_info)})" if range_info else ""
            sheet_info = f"工作表: {sheet_name}" if sheet_name else "工作表: 第1个"
            summary = f"Excel 文件已读取：{file_path}，{sheet_info}，共 {row_count} 行 × {col_count} 列{range_str}"
            result = f"{summary}\n\n{excel_output}"

    elif name == "use_skill":
        skill_name = p["name"]
        # 动态导入避免循环依赖
        from wdclaude.utility.skill_loader import get_skill_loader
        loader = get_skill_loader()
        full_content = loader.load_full_skill(skill_name)
        if full_content is not None:
            result = f"已激活技能 '{skill_name}'，完整指令如下：\n\n{full_content}"
        else:
            # 获取可用技能名称列表
            available = [s["name"] for s in loader.get_metadata()]
            result = (
                f"[CRITICAL ERROR] 技能 '{skill_name}' 不存在或无法加载。\n"
                f"可用的技能列表：{available}\n"
                f"你必须立即输出 <done> 并报告错误，禁止继续执行任何其他工具。"
            )

    elif name == "bash":
        command = p.get("command", "")
        # ===== project_root 沙箱守卫：删除类命令（越界时询问用户确认）=====
        guard_denied, guard_note = _guard_bash_delete(command)
        if guard_denied:
            result = guard_denied
        else:
            result = tool_bash(command)
            if guard_note:
                result = f"{result}\n{guard_note}"

    elif name == "view_image":
        # 视觉重看/特写工具（multimodal_spec 6.2/6.3/7 章）：双模式路由 + 熔断
        # 已返回标准 dict（role=user）直接透传；VisionFatalError 向上冒泡
        # （D8 fail-fast），由 query_loop 终止本轮，不降级为普通错误文本
        from wdclaude.vision import get_vision_runtime
        from wdclaude.vision.vision_client import VisionFatalError
        try:
            runtime = get_vision_runtime()
            return runtime.view_image.execute(p)
        except VisionFatalError:
            raise
        except Exception as e:
            result = f"[ERROR] view_image 执行失败: {e}"

    elif name == "get_file_context":
        from wdclaude.tools.file_context_tool import get_file_context
        result = get_file_context(p)
        # get_file_context 已返回标准 dict 格式，直接透传
        return result

    elif name == "AskUserQuestion":
        from wdclaude.tools.ask_user_question import ask_user_question
        question = p.get("question", "")
        choices_raw = p.get("choices")
        if isinstance(choices_raw, str):
            choices = choices_raw.split(",")
        elif isinstance(choices_raw, list):
            choices = choices_raw if choices_raw else None
        else:
            choices = None
        result = ask_user_question(question=question, choices=choices)

    elif name == "image_generate":
        from wdclaude.tools import media_gen as _mg
        result = _mg.generate_image(p)

    elif name == "video_generate":
        from wdclaude.tools import media_gen as _mg
        result = _mg.generate_video(p)

    elif name == "video_info":
        from wdclaude.tools import video_tool as _vt
        return _vt.run_video_info(p)

    elif name == "video_grab":
        from wdclaude.tools import video_tool as _vt
        return _vt.run_video_grab(p)

    elif name in ("web_search", "web_fetch"):
        # 双通道输出：llm_text 注入 LLM 上下文（走下方通用包装），
        # display 交已注册的 CLI 渲染回调（引擎不 import cli_print）
        from wdclaude.tools import web_search as _ws
        if name == "web_search":
            outcome = _ws.execute_web_search(p)
        else:
            outcome = _ws.execute_web_fetch(p)
        _dispatch_web_display(outcome.get("display"))
        result = outcome.get("llm_text", "")

    else:
        # ===== 提供者工具分发（Computer Use，默认关闭时不命中）=====
        # 命中内建工具走上方原有路径（零改动）；命中提供者才进入提供者实现；
        # 未命中仍返回今天的 "unknown llm_tool" 提示
        try:
            from wdclaude.llm_tool.registry import tool_registry
            provider_result = tool_registry.execute(name, p)
        except Exception as e:
            provider_result = None
            logger.warning(f"提供者分发异常 [{name}]: {e}")
        if provider_result is not None:
            return provider_result
        result = "unknown llm_tool"

    # AskUserQuestion 已经返回标准 dict 格式，直接透传
    if name == "AskUserQuestion" and isinstance(result, dict):
        return result

    # 返回 dict，不是 list
    if name == "bash":
        tool_result = {
            "role": "system",
            "content": f"[{name}] 工具执行结果：\n{result}"
        }
    else:
        tool_result = {
            "role": "system",
            "content": f"[{name}] 工具执行结果：{result}"
        }

    return tool_result


def execute_tools(tools: list) -> list[dict]:
    """
    执行工具列表，返回 API 消息格式（供下一轮对话使用）。
    每个结果包装为 {"role": "user", "content": "[llm_tool] 结果..."}
    """
    results = []
    for t in tools:
        t_results = execute_code_tool(t)
        results.append(t_results)

    return results
