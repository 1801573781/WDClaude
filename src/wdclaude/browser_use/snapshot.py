"""语义快照与 ref 表（设计稿第 5 章）。

主视图：Accessibility.getFullAXTree -> 过滤出可交互节点 + 文本摘要。
兜底：AX 树过稀时，用 Runtime.evaluate 扫 DOM 可交互标签补一份候选。
每次快照生成全新 ref 表（b1..bN），只对最近一次快照有效。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple


# 可交互角色（AXRole value 小写比较）
INTERACTIVE_ROLES = frozenset({
    "link", "button", "textbox", "searchbox", "combobox", "checkbox",
    "radio", "radiogroup", "menuitem", "menuitemcheckbox", "menuitemradio",
    "tab", "switch", "slider", "spinbutton", "listbox", "option",
    "treeitem", "menu", "menubar", "toolbar", "dialog", "alertdialog",
    "date", "inputtime", "ColorWell".lower(),
})

# 有价值的文本角色
TEXT_ROLES = frozenset({"statictext", "heading", "paragraph", "listitem", "cell"})

# 忽略的结构性角色
SKIP_ROLES = frozenset({
    "none", "presentation", "generic", "rootwebarea", "webarea",
    "inlinetextbox", "linebreak", "root",
})

# 从 AX properties 里抽取的有用属性名
_ATTR_KEYS = ("url", "checked", "disabled", "required", "focused",
              "expanded", "selected", "pressed", "invalid", "value")


class RefEntry:
    """一个 ref 的解析信息。"""

    def __init__(self, ref: str, role: str = "", name: str = "",
                 backend_node_id: Optional[int] = None,
                 attrs: Optional[Dict[str, Any]] = None,
                 is_password: bool = False,
                 by_selector: str = ""):
        self.ref = ref
        self.role = role
        self.name = name
        self.backend_node_id = backend_node_id
        self.attrs = attrs or {}
        self.is_password = is_password
        self.by_selector = by_selector  # DOM 兜底时用的选择器（如 [data-wdc-ref="b1"]）

    def meta(self) -> Dict[str, Any]:
        return {
            "ref": self.ref,
            "role": self.role,
            "name": self.name,
            "backend_node_id": self.backend_node_id,
            "attrs": self.attrs,
            "is_password": self.is_password,
            "selector": self.by_selector,
        }


class RefTable:
    """ref 表（b1..bN，仅本快照有效）。"""

    def __init__(self):
        self._by_ref: Dict[str, RefEntry] = {}


    def reset(self) -> None:
        self._by_ref.clear()


    def add(self, entry: RefEntry) -> None:
        self._by_ref[entry.ref] = entry


    def meta_of(self, ref: str) -> Optional[RefEntry]:
        return self._by_ref.get(ref)


    def resolve(self, ref: str) -> Tuple[Optional[RefEntry], str]:
        """解析 ref。返回 (entry, err_code)。"""
        r = str(ref or "").strip()
        if not r:
            return None, "invalid_params"
        if r[0] not in ("b", "B"):
            return None, "ref_namespace"
        entry = self._by_ref.get(r)
        if entry is None:
            return None, "stale_ref"
        return entry, ""


    def __len__(self) -> int:
        return len(self._by_ref)


    def all_entries(self) -> List[RefEntry]:
        return list(self._by_ref.values())


class SnapshotResult:
    """一次快照的结果。"""

    def __init__(self):
        self.text: str = ""
        self.ref_table = RefTable()
        self.interactive_count: int = 0
        self.truncated: bool = False
        self.url: str = ""
        self.title: str = ""
        self.source: str = "ax"


def _prop_value(node: Dict[str, Any], key: str) -> Any:
    for p in node.get("properties") or []:
        if not isinstance(p, dict):
            continue
        if str(p.get("name", "")).lower() == key:
            v = p.get("value")
            if isinstance(v, dict):
                return v.get("value")
            return v
    return None


def _role_of(node: Dict[str, Any]) -> str:
    role = node.get("role") or {}
    if isinstance(role, dict):
        return str(role.get("value", "") or "").lower()
    return str(role or "").lower()


def _name_of(node: Dict[str, Any]) -> str:
    name = node.get("name") or {}
    if isinstance(name, dict):
        return str(name.get("value", "") or "")
    return str(name or "")


def _value_of(node: Dict[str, Any]) -> str:
    v = node.get("value")
    if isinstance(v, dict):
        return str(v.get("value", "") or "")
    return str(v or "")


def _extract_attr_summary(node: Dict[str, Any], role: str) -> Dict[str, Any]:
    """抽 2-3 个关键属性（url/checked/disabled/...）。"""
    attrs: Dict[str, Any] = {}
    for k in _ATTR_KEYS:
        v = _prop_value(node, k)
        if v is None:
            continue
        if k == "disabled" and v is False:
            continue
        attrs[k] = v
    val = _value_of(node)
    if val and role in ("textbox", "searchbox", "combobox", "slider", "spinbutton"):
        attrs["value"] = val
    return attrs


def _truncate(text: str, max_chars: int) -> str:
    t = str(text or "").strip()
    if max_chars and len(t) > max_chars:
        return t[:max(1, max_chars - 1)] + "…"
    return t


class SnapshotAssembler:
    """快照组装器（AX 为主，DOM 兜底）。"""

    def __init__(self):
        self.ref_table = RefTable()
        self._last_text = ""
        self._last_source = "ax"


    # ---------------- 主入口 ----------------
    def take(self, conn, cfg: Any = None,
             filter_text: str = "", max_nodes: Optional[int] = None) -> SnapshotResult:
        """抓一次语义快照。"""
        res = SnapshotResult()
        res.ref_table = RefTable()
        self.ref_table = res.ref_table

        max_nodes = int(max_nodes or getattr(cfg, "snapshot_max_nodes", 120) or 120)
        max_chars = int(getattr(cfg, "snapshot_max_chars", 6000) or 6000)
        name_max = int(getattr(cfg, "snapshot_name_max_chars", 60) or 60)

        # 页面基本信息
        info = self._page_info(conn)
        res.url = info.get("url", "")
        res.title = info.get("title", "")
        width = info.get("width", 0)
        height = info.get("height", 0)

        # AX 树
        try:
            conn.call("Accessibility.enable")
        except Exception:
            pass
        ax_nodes: List[Dict[str, Any]] = []
        try:
            raw = conn.call("Accessibility.getFullAXTree")
            ax_nodes = list((raw or {}).get("nodes") or [])
        except Exception:
            ax_nodes = []

        interactive, texts = self._walk_ax(ax_nodes)

        source = "ax"
        if len(interactive) < 3:
            dom_items = self._dom_fallback(conn)
            if dom_items:
                source = "dom"
                interactive = dom_items
                if not texts:
                    texts = self._dom_texts(conn)
        res.source = source
        self._last_source = source

        # 过滤（可选）
        f = str(filter_text or "").strip().lower()
        if f:
            interactive = [
                n for n in interactive
                if f in str(n.get("name", "")).lower()
                or f in str(n.get("role", "")).lower()
                or f in str((n.get("attrs") or {}).get("url", "")).lower()
            ]
            texts = [t for t in texts if f in t.lower()]

        total = len(interactive)
        kept = interactive[:max_nodes]
        truncated = total > len(kept)

        # 输出组装
        lines: List[str] = []
        header = (f'[snapshot] url={res.url} title={res.title} '
                  f"visible={width}x{height} interactive={total} "
                  f"truncated={'true' if truncated else 'false'} source={source}")
        lines.append(header)

        for i, item in enumerate(kept, start=1):
            ref = f"b{i}"
            attrs = item.get("attrs") or {}
            entry = RefEntry(
                ref=ref,
                role=str(item.get("role", "")),
                name=str(item.get("name", "")),
                backend_node_id=item.get("backend_node_id"),
                attrs=attrs,
                is_password=bool(item.get("is_password")),
                by_selector=str(item.get("selector", "")),
            )
            res.ref_table.add(entry)
            lines.append(self._format_node(ref, entry, name_max))

        res.interactive_count = total
        res.truncated = truncated

        # 文本块（最多 8 条，每条 120 字符）
        text_lines: List[str] = []
        seen = set()
        for t in texts:
            t = _truncate(t, 120)
            if not t or t in seen:
                continue
            seen.add(t)
            text_lines.append(t)
            if len(text_lines) >= 8:
                break
        for tl in text_lines:
            lines.append(f"text: {tl}")

        body = "\n".join(lines)
        if max_chars and len(body) > max_chars:
            body = body[:max(1, max_chars - 60)]
            body += ("\n... (快照已按字符预算截断；可调用 browser_snapshot filter=..."
                     " 或 browser_scroll 后再快照)")
            res.truncated = True
            # 截断后 ref 可能不完整，ref 表保留（模型按可见部分引用）
        if truncated:
            body += ("\n提示: 节点数超出上限，可 browser_snapshot filter=<关键词> "
                     "或 browser_scroll 后再快照")

        res.text = body
        self._last_text = body
        return res


    # ---------------- AX 树遍历 ----------------
    def _walk_ax(self, nodes: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
        if not nodes:
            return [], []
        by_id: Dict[str, Dict[str, Any]] = {}
        for n in nodes:
            nid = str(n.get("nodeId", ""))
            if nid:
                by_id[nid] = n

        # 找根：没有父的节点（AX 只有一个 root）
        children_ids = set()
        for n in nodes:
            for cid in n.get("childIds") or []:
                children_ids.add(str(cid))
        root = None
        for n in nodes:
            if str(n.get("nodeId", "")) not in children_ids:
                root = n
                break
        if root is None:
            root = nodes[0]

        interactive: List[Dict[str, Any]] = []
        texts: List[str] = []

        stack: List[Tuple[Dict[str, Any], int]] = [(root, 0)]
        seen_ids = set()
        while stack:
            node, depth = stack.pop(0)
            nid = str(node.get("nodeId", ""))
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
            if depth > 40:
                continue

            if not node.get("ignored"):
                role = _role_of(node)
                name = _name_of(node)
                if role in SKIP_ROLES:
                    pass
                elif role in INTERACTIVE_ROLES:
                    is_pw = self._is_password(node, role, name)
                    attrs = _extract_attr_summary(node, role)
                    interactive.append({
                        "role": role,
                        "name": name,
                        "backend_node_id": node.get("backendDOMNodeId"),
                        "attrs": attrs,
                        "is_password": is_pw,
                    })
                elif role in TEXT_ROLES or role == "statictext":
                    if name:
                        texts.append(name)
                elif role == "" and name:
                    texts.append(name)

            for cid in node.get("childIds") or []:
                c = by_id.get(str(cid))
                if c is not None:
                    stack.append((c, depth + 1))

        return interactive, texts


    @staticmethod
    def _is_password(node: Dict[str, Any], role: str, name: str) -> bool:
        """密码框判定（不读值）。"""
        if role not in ("textbox", "searchbox"):
            return False
        if str(_prop_value(node, "protected") or "").lower() == "true":
            return True
        low = str(name or "").lower()
        return ("密码" in low) or ("password" in low)


    # ---------------- DOM 兜底 ----------------
    def _dom_fallback(self, conn) -> List[Dict[str, Any]]:
        """AX 树过稀时扫 DOM 可交互元素（分配 data-wdc-ref 属性）。"""
        js = r"""
(function(){
  try {
    var sel = 'a[href],button,input,select,textarea,label,[role=button],[role=link],[role=textbox],[role=checkbox],[role=radio],[role=combobox],[role=tab],[contenteditable=true]';
    var els = document.querySelectorAll(sel);
    var out = [];
    var idx = 0;
    for (var i = 0; i < els.length && idx < 200; i++) {
      var el = els[i];
      var r = el.getBoundingClientRect();
      if (r.width <= 0 && r.height <= 0) continue;
      var st = window.getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden') continue;
      idx++;
      var ref = 'b' + idx;
      el.setAttribute('data-wdc-ref', ref);
      var tag = (el.tagName || '').toLowerCase();
      var role = el.getAttribute('role') || tag;
      if (tag === 'a') role = 'link';
      if (tag === 'button') role = 'button';
      if (tag === 'input') {
        var t = (el.getAttribute('type') || 'text').toLowerCase();
        role = (t === 'button' || t === 'submit' || t === 'reset') ? 'button' : (t === 'checkbox' ? 'checkbox' : (t === 'radio' ? 'radio' : 'textbox'));
      }
      var nm = el.getAttribute('aria-label') || el.getAttribute('title') || (el.innerText || '').trim() || el.getAttribute('placeholder') || el.getAttribute('name') || '';
      nm = nm.replace(/\s+/g, ' ').slice(0, 80);
      var attrs = {};
      if (tag === 'a') attrs.url = el.getAttribute('href') || '';
      if (el.getAttribute('placeholder')) attrs.placeholder = el.getAttribute('placeholder');
      if (el.disabled) attrs.disabled = true;
      if (el.type && el.type.toLowerCase() === 'password') attrs.password = true;
      out.push({ role: role, name: nm, attrs: attrs, selector: '[data-wdc-ref="' + ref + '"]' });
    }
    return JSON.stringify(out);
  } catch (e) { return JSON.stringify([]); }
})()
"""
        try:
            raw = conn.call("Runtime.evaluate", {
                "expression": js, "returnByValue": True, "awaitPromise": False,
            })
            val = (raw or {}).get("result", {}).get("value")
            items = json.loads(val) if val else []
        except Exception:
            return []
        out: List[Dict[str, Any]] = []
        for it in items or []:
            is_pw = bool((it.get("attrs") or {}).get("password"))
            if is_pw:
                it["is_password"] = True
            out.append(it)
        return out


    def _dom_texts(self, conn) -> List[str]:
        js = r"""
(function(){
  try {
    var body = document.body ? document.body.innerText : '';
    return body || '';
  } catch (e) { return ''; }
})()
"""
        try:
            raw = conn.call("Runtime.evaluate", {
                "expression": js, "returnByValue": True,
            })
            val = (raw or {}).get("result", {}).get("value") or ""
        except Exception:
            return []
        lines: List[str] = []
        for line in str(val).splitlines():
            line = line.strip()
            if line:
                lines.append(line)
            if len(lines) >= 8:
                break
        return lines


    # ---------------- 页面信息 ----------------
    def _page_info(self, conn) -> Dict[str, Any]:
        js = r"""
(function(){
  try {
    return JSON.stringify({
      url: location.href,
      title: document.title,
      width: window.innerWidth,
      height: window.innerHeight
    });
  } catch (e) { return JSON.stringify({url: '', title: '', width: 0, height: 0}); }
})()
"""
        try:
            raw = conn.call("Runtime.evaluate", {
                "expression": js, "returnByValue": True,
            })
            val = (raw or {}).get("result", {}).get("value")
            if val:
                d = json.loads(val)
                if isinstance(d, dict):
                    return d
        except Exception:
            pass
        return {"url": "", "title": "", "width": 0, "height": 0}


    # ---------------- 格式化单节点 ----------------
    @staticmethod
    def _format_node(ref: str, entry: RefEntry, name_max: int) -> str:
        parts = [f"{ref} role={entry.role or 'unknown'}"]
        nm = entry.name
        if entry.is_password:
            nm = "<password>"
        parts.append(f"name={_truncate(nm, name_max)}")
        attrs = entry.attrs or {}
        shown = 0
        for k in ("url", "value", "placeholder", "checked", "disabled",
                  "required", "focused", "expanded", "selected"):
            if k in attrs and attrs[k] not in (None, "", False):
                v = attrs[k]
                parts.append(f"{k}={_truncate(str(v), 120)}")
                shown += 1
            if shown >= 3:
                break
        return " ".join(parts)


    # ---------------- 最近快照文本 ----------------
    def last_text(self) -> str:
        return self._last_text or ""
