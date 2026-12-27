"""Windows UIA 后端（L3 真实实现，仅 Windows 可用）。

覆盖设计稿第二章 L3 职责：
- UIA COM 封装（comtypes / pywin32 可选依赖，缺失即抛错 → 上层降级）
- 窗口枚举、目标窗口截图（PrintWindow + PW_RENDERFULLCONTENT）
- DPI 感知（Per-Monitor V2，启动即设并复核）
- SendInput 输入注入（点击/文本/按键）、应用启动
- 进程令牌完整性级别与锁屏/安全桌面检测
- 能力自检（capabilities）

依赖缺失时本模块 import 不报错，实例化时才探测（保证主进程可用性）。
坐标一律使用物理像素（DPI 感知后 UIA bounds 与截图坐标一致）。
"""

from __future__ import annotations

import base64
import ctypes
import io
import sys
import time
from typing import Any, Dict, List, Optional

# UIA 属性/模式常量（COM 接口 GUID 由 comtypes 生成）
UIA_ROOT_ELEMENT = None  # 运行时赋值

_DEFAULT_LONG_EDGE = 1280
_DEFAULT_JPEG_QUALITY = 75

# Windows 常量
_PW_RENDERFULLCONTENT = 0x00000002
_SRCCOPY = 0x00CC0020
_DIB_RGB_COLORS = 0
_VK_ESCAPE = 0x1B


def _is_windows() -> bool:
    return sys.platform.startswith("win")


class WindowsUiaBackend:
    """真实 UIA 后端。

    所有系统调用都包裹在 try/except 中：任何单点失败返回可读错误，
    不让辅助进程崩溃（崩溃由上层看门狗重启）。
    """

    version = "uia-1"


    def __init__(self, long_edge: int = _DEFAULT_LONG_EDGE,
                 jpeg_quality: int = _DEFAULT_JPEG_QUALITY):
        if not _is_windows():
            raise RuntimeError("Windows UIA 后端仅支持 Windows 平台")
        self.long_edge = int(long_edge)
        self.jpeg_quality = int(jpeg_quality)
        self._dpi_aware = False
        self._uia = None
        self._win32gui = None
        self._win32ui = None
        self._win32con = None
        self._win32process = None
        self._win32api = None
        self._trees_cache: Dict[int, Dict[str, Any]] = {}
        self._init_dpi_awareness()
        self._load_dependencies()


    # ---------------- 依赖与 DPI ----------------
    def _init_dpi_awareness(self) -> None:
        """启动即设 Per-Monitor V2 DPI 感知（设计稿第五章第 1 节）。"""
        try:
            user32 = ctypes.windll.user32
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
            try:
                user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
                self._dpi_aware = True
            except Exception:
                try:
                    shcore = ctypes.windll.shcore
                    shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
                    self._dpi_aware = True
                except Exception:
                    user32.SetProcessDPIAware()
                    self._dpi_aware = True
        except Exception:
            self._dpi_aware = False


    def _load_dependencies(self) -> None:
        """探测依赖（缺失即抛 RuntimeError → 上层降级为替身）。"""
        missing = []
        try:
            import comtypes  # noqa: F401
            from comtypes.client import GetModule  # noqa: F401
        except Exception:
            missing.append("comtypes")
        try:
            import win32gui  # noqa: F401
            import win32ui  # noqa: F401
            import win32con  # noqa: F401
            import win32process  # noqa: F401
            import win32api  # noqa: F401
        except Exception:
            missing.append("pywin32")
        if missing:
            raise RuntimeError(
                "缺少依赖: " + ", ".join(missing)
                + "（安装: pip install comtypes pywin32 Pillow）"
            )
        import win32gui as _wg
        import win32ui as _wu
        import win32con as _wc
        import win32process as _wp
        import win32api as _wa
        self._win32gui, self._win32ui = _wg, _wu
        self._win32con, self._win32process, self._win32api = _wc, _wp, _wa
        self._init_uia()


    def _init_uia(self) -> None:
        """初始化 UIA COM 接口（失败时树读取降级为仅截图）。"""
        try:
            import comtypes.client
            # 生成并加载 UIAutomationClient 类型库
            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as UIA
            uia = comtypes.client.CreateObject(
                "{ff48dba4-60ef-4201-aa87-54103eef594e}",
                interface=UIA.IUIAutomation,
            )
            self._uia = uia
            self._uia_mod = UIA
        except Exception:
            self._uia = None


    # ---------------- 能力 ----------------
    def capabilities(self) -> List[str]:
        caps = ["list_windows", "screenshot", "input_action", "window_action",
                "launch_app", "security_probe"]
        if self._uia is not None:
            caps.extend(["observe", "query_elements", "mode_action", "wait_for"])
        return caps


    def handshake(self, **kwargs) -> Dict[str, Any]:
        return {
            "protocol": "1",
            "helper_version": self.version,
            "capabilities": self.capabilities(),
            "platform": "win32",
            "dpi_aware": bool(self._dpi_aware),
        }


    # ---------------- 窗口枚举 ----------------
    def _window_info(self, hwnd: int) -> Dict[str, Any]:
        """采集单个顶层窗口信息（物理像素矩形）。"""
        wg = self._win32gui
        title = wg.GetWindowText(hwnd)
        class_name = wg.GetClassName(hwnd)
        left, top, right, bottom = wg.GetWindowRect(hwnd)
        _, pid = self._win32process.GetWindowThreadProcessId(hwnd)
        exe = self._query_exe(pid)
        visible = bool(wg.IsWindowVisible(hwnd))
        foreground = bool(hwnd == wg.GetForegroundWindow())
        elevated = self._is_elevated(pid)
        return {
            "window_id": int(hwnd),
            "title": title,
            "process": exe.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] or str(pid),
            "exe": exe,
            "pid": int(pid),
            "class_name": class_name,
            "rect": [int(left), int(top), int(right - left), int(bottom - top)],
            "elevated": elevated,
            "foreground": foreground,
            "visible": visible,
        }


    @staticmethod
    def _query_exe(pid: int) -> str:
        """按 pid 查可执行文件路径（失败返回空串）。"""
        try:
            import psutil  # type: ignore
            return str(psutil.Process(int(pid)).exe())
        except Exception:
            pass
        try:
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not h:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = ctypes.c_ulong(1024)
                ok = ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
                return buf.value if ok else ""
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            return ""


    def _is_elevated(self, pid: int) -> bool:
        """检测目标进程是否以更高完整性级别运行（UIPI 限制）。"""
        try:
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return False
            try:
                token = ctypes.c_void_p()
                if not ctypes.windll.advapi32.OpenProcessToken(h, 0x0008, ctypes.byref(token)):
                    return False
                try:
                    level = ctypes.c_ulong()
                    ret_len = ctypes.c_ulong()
                    ok = ctypes.windll.advapi32.GetTokenInformation(
                        token, 25,  # TokenIntegrityLevel
                        ctypes.byref(level), 4, ctypes.byref(ret_len))
                    return bool(ok) and int(level.value) >= 0x3000  # High
                finally:
                    ctypes.windll.kernel32.CloseHandle(token)
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            return False


    def list_windows(self, include_hidden: bool = False, **kwargs) -> Dict[str, Any]:
        wg = self._win32gui
        out: List[Dict[str, Any]] = []

        def _cb(hwnd, _param):
            try:
                if not include_hidden and not wg.IsWindowVisible(hwnd):
                    return True
                if not wg.GetWindowText(hwnd):
                    return True
                out.append(self._window_info(hwnd))
            except Exception:
                pass
            return True

        wg.EnumWindows(_cb, None)
        return {"windows": out}


    # ---------------- UIA 树 ----------------
    def _uia_children(self, elem, depth: int, max_depth: int, max_nodes: int,
                      counter: List[int]) -> List[Dict[str, Any]]:
        """递归枚举 UIA 子树（深度/节点双上限）。"""
        UIA = getattr(self, "_uia_mod", None)
        if depth > max_depth or counter[0] >= max_nodes:
            return []
        children: List[Dict[str, Any]] = []
        try:
            walker = UIA.ControlViewWalker if hasattr(UIA, "ControlViewWalker") else None
        except Exception:
            walker = None
        try:
            walker = self._uia.ControlViewWalker
        except Exception:
            walker = None
        if walker is None:
            return []
        try:
            child = walker.GetFirstChildElement(elem)
        except Exception:
            return []
        while child is not None and counter[0] < max_nodes:
            counter[0] += 1
            node = self._decode_element(child)
            node["children"] = self._uia_children(child, depth + 1, max_depth, max_nodes, counter)
            children.append(node)
            try:
                child = walker.GetNextSiblingElement(child)
            except Exception:
                break
        return children


    def _decode_element(self, elem) -> Dict[str, Any]:
        """把 UIA 元素解码为压缩前节点字典。"""
        try:
            name = elem.CurrentName or ""
        except Exception:
            name = ""
        try:
            control_type = elem.CurrentControlType
            role = self._control_type_name(control_type)
        except Exception:
            role = "Unknown"
        try:
            rect = elem.CurrentBoundingRectangle  # noqa: F841
            bounds = [int(rect.left), int(rect.top),
                      int(rect.right - rect.left), int(rect.bottom - rect.top)]
        except Exception:
            bounds = [0, 0, 0, 0]
        try:
            enabled = bool(elem.CurrentIsEnabled)
        except Exception:
            enabled = True
        try:
            is_password = bool(elem.CurrentIsPassword)
        except Exception:
            is_password = False
        patterns: List[str] = []
        for pid, label in (
            (getattr(self._uia_mod, "UIA_InvokePatternId", 10000), "invoke"),
            (getattr(self._uia_mod, "UIA_ValuePatternId", 10002), "value"),
            (getattr(self._uia_mod, "UIA_TogglePatternId", 10015), "toggle"),
            (getattr(self._uia_mod, "UIA_SelectionItemPatternId", 10010), "select"),
            (getattr(self._uia_mod, "UIA_ScrollPatternId", 10004), "scroll"),
        ):
            try:
                if elem.GetCurrentPattern(pid):
                    patterns.append(label)
            except Exception:
                pass
        try:
            runtime_id = str(elem.GetRuntimeId())
        except Exception:
            runtime_id = ""
        return {
            "node_id": runtime_id or f"{role}:{name}:{bounds}",
            "role": role,
            "name": name,
            "patterns": patterns,
            "bounds": bounds,
            "enabled": enabled,
            "visible": True,
            "is_password": is_password,
            "children": [],
        }


    def _control_type_name(self, ctype: int) -> str:
        UIA = getattr(self, "_uia_mod", None)
        if UIA is None:
            return str(ctype)
        for attr in dir(UIA):
            if attr.startswith("UIA_") and attr.endswith("ControlTypeId"):
                try:
                    if getattr(UIA, attr) == ctype:
                        return attr[len("UIA_"):-len("ControlTypeId")] + "Control"
                except Exception:
                    continue
        return str(ctype)


    def _tree_of(self, hwnd: int, max_depth: int = 6,
                 max_nodes: int = 200) -> Optional[List[Dict[str, Any]]]:
        """读取目标窗口的 UIA 树（失败返回 None → 上层降级为仅截图）。"""
        if self._uia is None:
            return None
        UIA = self._uia_mod
        try:
            elem = self._uia.ElementFromHandle(int(hwnd))
            counter = [0]
            root = self._decode_element(elem)
            root["children"] = self._uia_children(
                elem, 1, max_depth, max_nodes, counter)
            return [root]
        except Exception:
            return None


    # ---------------- 截图 ----------------
    def _screenshot_of(self, hwnd: int) -> Optional[Dict[str, Any]]:
        """目标窗口区域截图（PrintWindow + PW_RENDERFULLCONTENT）。"""
        wg = self._win32gui
        wu = self._win32ui
        try:
            left, top, right, bottom = wg.GetWindowRect(hwnd)
            width, height = right - left, bottom - top
            if width <= 0 or height <= 0:
                return None
            hwnd_dc = wg.GetWindowDC(hwnd)
            mfc_dc = wu.CreateDCFromHandle(hwnd_dc)
            save_dc = mfc_dc.CreateCompatibleDC()
            bitmap = wu.CreateBitmap()
            bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
            save_dc.SelectObject(bitmap)
            ctypes.windll.user32.PrintWindow(int(hwnd), save_dc.GetSafeHdc(),
                                             _PW_RENDERFULLCONTENT)
            bmp_info = bitmap.GetInfo()
            bmp_str = bitmap.GetBitmapBits(True)
            try:
                from PIL import Image
                import struct
            except Exception:
                return None
            img = Image.frombuffer(
                "RGB", (bmp_info["bmWidth"], bmp_info["bmHeight"]),
                bmp_str, "raw", "BGRX", 0, 1,
            )
            # 缩到最长边上限
            long_edge = max(img.size)
            if long_edge > self.long_edge:
                scale = self.long_edge / float(long_edge)
                img = img.resize((max(1, int(img.size[0] * scale)),
                                  max(1, int(img.size[1] * scale))), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=self.jpeg_quality)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return {
                "data_url": f"data:image/jpeg;base64,{b64}",
                "width": img.size[0], "height": img.size[1],
                "long_edge": max(img.size),
            }
        except Exception:
            return None
        finally:
            try:
                save_dc.DeleteDC()
                mfc_dc.DeleteDC()
                wg.ReleaseDC(hwnd, hwnd_dc)
                bitmap.DeleteObject()
            except Exception:
                pass


    def observe(self, window_id: int = 0, include_tree: bool = True,
                include_screenshot: bool = True, tree_depth: int = 6,
                tree_nodes: int = 200, value_max_chars: int = 80,
                **kwargs) -> Dict[str, Any]:
        hwnd = int(window_id)
        win = self._window_info(hwnd)
        tree = self._tree_of(hwnd, tree_depth, tree_nodes) if include_tree else []
        degraded = include_tree and tree is None
        shot = self._screenshot_of(hwnd) if include_screenshot else None
        modals = self._detect_modals(hwnd)
        return {
            "window": win,
            "tree": tree or [],
            "screenshot": shot,
            "modal_windows": modals,
            "tree_degraded": bool(degraded),
            "timestamp": time.time(),
        }


    def _detect_modals(self, hwnd: int) -> List[Dict[str, Any]]:
        """检测当前窗口所属进程的可见模态/弹窗（简易实现）。"""
        modals: List[Dict[str, Any]] = []
        try:
            wg = self._win32gui
            _, target_pid = self._win32process.GetWindowThreadProcessId(hwnd)

            def _cb(h, _p):
                try:
                    if not wg.IsWindowVisible(h):
                        return True
                    _, pid = self._win32process.GetWindowThreadProcessId(h)
                    if pid == target_pid and h != hwnd and wg.GetWindowText(h):
                        modals.append({
                            "window_id": int(h),
                            "title": wg.GetWindowText(h),
                            "process": str(pid),
                            "modal": True,
                        })
                except Exception:
                    pass
                return True

            wg.EnumWindows(_cb, None)
        except Exception:
            pass
        return modals


    def query_elements(self, window_id: int = 0, role: str = "",
                       name_pattern: str = "", limit: int = 20,
                       **kwargs) -> Dict[str, Any]:
        tree = self._tree_of(int(window_id)) or []
        out: List[Dict[str, Any]] = []

        def walk(nodes):
            for n in nodes:
                if len(out) >= int(limit):
                    return
                ok_role = (not role) or (str(n.get("role", "")).lower() == role.lower())
                ok_name = (not name_pattern) or (
                    name_pattern.lower() in str(n.get("name", "")).lower())
                if ok_role and ok_name:
                    out.append(n)
                walk(n.get("children") or [])

        walk(tree)
        return {"nodes": out}


    def wait_for(self, window_id: int = 0, condition: Optional[Dict[str, Any]] = None,
                 timeout_ms: int = 3000, **kwargs) -> Dict[str, Any]:
        """等待条件成立（exists / pixel_stable 简易实现）。"""
        deadline = time.time() + max(0.0, int(timeout_ms) / 1000.0)
        start = time.time()
        cond = condition or {}
        kind = str(cond.get("kind") or "exists")
        while time.time() < deadline:
            try:
                if kind == "exists":
                    nodes = self.query_elements(window_id, cond.get("role", ""),
                                                cond.get("name", ""), 1).get("nodes") or []
                    if nodes:
                        return {"satisfied": True,
                                "elapsed_ms": int((time.time() - start) * 1000),
                                "snapshot_hash": ""}
                else:
                    shot_a = self._screenshot_of(int(window_id))
                    time.sleep(0.15)
                    shot_b = self._screenshot_of(int(window_id))
                    if shot_a and shot_b and shot_a["data_url"] == shot_b["data_url"]:
                        return {"satisfied": True,
                                "elapsed_ms": int((time.time() - start) * 1000),
                                "snapshot_hash": ""}
            except Exception:
                pass
            time.sleep(0.2)
        return {"satisfied": False,
                "elapsed_ms": int((time.time() - start) * 1000),
                "snapshot_hash": ""}


    # ---------------- 动作 ----------------
    def mode_action(self, window_id: int = 0, ref: str = "", action: str = "",
                    value: str = "", direction: str = "", amount: int = 1,
                    settle_timeout_ms: int = 1000, **kwargs) -> Dict[str, Any]:
        """模式动作：真实实现需要按 ref 解析到 UIA 元素。

        为控制复杂度，这里通过 UIA 元素提供者的简单查找（按 runtime_id 匹配）
        尝试调用模式；找不到则抛 ValueError（上层转成 stale_ref/element_gone）。
        """
        if self._uia is None:
            raise RuntimeError("UIA 不可用（仅截图模式）")
        elem = self._find_element(int(window_id), str(ref))
        if elem is None:
            raise ValueError(f"元素不存在或 ref 已过期: {ref}")

        UIA = self._uia_mod
        effect: Dict[str, Any] = {"changed": True}
        # comtypes 的 GetCurrentPattern 返回 POINTER(IUnknown)，必须 QueryInterface
        # 到具体模式接口（IUIAutomationInvokePattern 等）才能调用其方法，否则报
        # "'POINTER(IUnknown)' object has no attribute 'Invoke'"。
        pattern_table = {
            "invoke": ("UIA_InvokePatternId", 10000, "IUIAutomationInvokePattern", "Invoke", ()),
            "value": ("UIA_ValuePatternId", 10002, "IUIAutomationValuePattern", "SetValue", (str(value),)),
            "toggle": ("UIA_TogglePatternId", 10015, "IUIAutomationTogglePattern", "Toggle", ()),
            "select": ("UIA_SelectionItemPatternId", 10010, "IUIAutomationSelectionItemPattern", "Select", ()),
        }
        try:
            if action == "scroll":
                pat = self._get_pattern(uia_mod=UIA, elem=elem,
                                        pattern_id=getattr(UIA, "UIA_ScrollPatternId", 10004),
                                        iface_name="IUIAutomationScrollPattern")
                if str(direction).lower() in ("down", "vertical"):
                    pat.Scroll(0, max(1, int(amount)))
                else:
                    pat.Scroll(max(1, int(amount)), 0)
                effect["offsets"] = {"direction": direction, "amount": amount}
            elif action in pattern_table:
                id_attr, default_id, iface_name, method_name, method_args = pattern_table[action]
                pat = self._get_pattern(uia_mod=UIA, elem=elem,
                                        pattern_id=getattr(UIA, id_attr, default_id),
                                        iface_name=iface_name)
                getattr(pat, method_name)(*method_args)
                if action == "value":
                    effect["value"] = value
                elif action == "toggle":
                    effect["toggled"] = True
                elif action == "select":
                    effect["selected"] = True
            else:
                raise ValueError(f"不支持的 pattern 动作: {action}")
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(f"pattern 不可用（{action}）: {e}")
        return {
            "effect": effect,
            "stability": "stable",
            "snapshot_hash": "",
            "modal_windows": self._detect_modals(int(window_id)),
        }


    def _get_pattern(self, uia_mod, elem, pattern_id: int, iface_name: str):
        """取 UIA 模式对象并 QueryInterface 到具体模式接口（comtypes 必做）。"""
        import comtypes

        iface = getattr(uia_mod, iface_name)
        raw = elem.GetCurrentPattern(pattern_id)
        try:
            # 首选 GetCurrentPatternAs（直接返回强类型接口）
            return elem.GetCurrentPatternAs(pattern_id, iface)
        except Exception:
            pass
        return raw.QueryInterface(iface)


    def _find_element(self, hwnd: int, ref: str):
        """按 ref（runtime_id 文本）在窗口树中查找元素对象。"""
        if not ref:
            return None
        try:
            root = self._uia.ElementFromHandle(int(hwnd))
        except Exception:
            return None
        walker = getattr(self._uia, "ControlViewWalker", None)
        if walker is None:
            return None
        try:
            stack = [root]
            while stack:
                elem = stack.pop()
                try:
                    if str(elem.GetRuntimeId()) == str(ref):
                        return elem
                except Exception:
                    pass
                try:
                    child = walker.GetFirstChildElement(elem)
                except Exception:
                    child = None
                while child is not None:
                    stack.append(child)
                    try:
                        child = walker.GetNextSiblingElement(child)
                    except Exception:
                        break
        except Exception:
            return None
        return None


    def input_action(self, window_id: int = 0, action: str = "click",
                     x: int = 0, y: int = 0, text: str = "",
                     keys: Optional[List[str]] = None,
                     foreground_required: bool = True, **kwargs) -> Dict[str, Any]:
        """坐标点击 / 文本输入 / 按键（物理像素 + SendInput）。"""
        hwnd = int(window_id)
        if foreground_required:
            fg = self._win32gui.GetForegroundWindow()
            if hwnd and fg != hwnd:
                raise ValueError("目标窗口不在前台（前置条件不满足，需先激活窗口）")
        occluded = self._is_occluded(hwnd, int(x), int(y))
        if occluded:
            return {"effect": {"changed": False}, "stability": "stable",
                    "snapshot_hash": "", "occluded": True}

        if action in ("click", "double_click"):
            self._send_click(int(x), int(y), double=(action == "double_click"))
        elif action in ("type_text", "paste"):
            self._send_text(str(text))
        elif action == "key":
            self._send_keys(keys or [])
        else:
            raise ValueError(f"不支持的输入动作: {action}")
        return {
            "effect": {"changed": True, "action": action},
            "stability": "stable",
            "snapshot_hash": "",
            "occluded": False,
        }


    def _is_occluded(self, hwnd: int, x: int, y: int) -> bool:
        """命中测试：检查目标点是否为该窗口本身（遮挡校验）。"""
        try:
            if not hwnd:
                return False
            hit = self._win32gui.WindowFromPoint((x, y))
            if not hit:
                return False
            return bool(hit != hwnd and self._win32gui.GetAncestor(
                hit, 2) != hwnd)  # GA_ROOT=2
        except Exception:
            return False


    def _send_click(self, x: int, y: int, double: bool = False) -> None:
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.02)
        for _ in range(2 if double else 1):
            user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
            user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP


    def _send_text(self, text: str) -> None:
        """逐字符注入（Unicode SendInput；换行用 VK_RETURN）。"""
        user32 = ctypes.windll.user32

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                        ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        class INPUT(ctypes.Structure):
            class _I(ctypes.Union):
                _fields_ = [("ki", KEYBDINPUT)]
            _anonymous_ = ("i",)
            _fields_ = [("type", ctypes.c_ulong), ("i", _I)]

        KEYEVENTF_UNICODE = 0x0004
        KEYEVENTF_KEYUP = 0x0002
        for ch in str(text):
            if ch == "\n":
                self._send_keys(["enter"])
                continue
            scan = ord(ch)
            for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
                inp = INPUT()
                inp.type = 1  # INPUT_KEYBOARD
                inp.ki = KEYBDINPUT(0, scan, flags, 0, None)
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


    def _send_keys(self, keys: List[str]) -> None:
        vk_map = {"enter": 0x0D, "tab": 0x09, "esc": 0x1B, "ctrl": 0x11,
                  "alt": 0x12, "shift": 0x10, "space": 0x20,
                  "backspace": 0x08, "delete": 0x2E,
                  "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27}
        user32 = ctypes.windll.user32
        codes = [vk_map.get(str(k).lower(), 0) for k in keys]
        codes = [c for c in codes if c]
        for c in codes:
            user32.keybd_event(c, 0, 0, 0)
        for c in reversed(codes):
            user32.keybd_event(c, 0, 2, 0)


    def window_action(self, window_id: int = 0, action: str = "activate",
                      x: int = 0, y: int = 0, width: int = 0, height: int = 0,
                      **kwargs) -> Dict[str, Any]:
        wg = self._win32gui
        hwnd = int(window_id)
        if action == "activate":
            # 最小化窗口（IsIconic）SetForegroundWindow 会直接失败，
            # 先 ShowWindow(SW_RESTORE) 还原再置前台
            if wg.IsIconic(hwnd):
                wg.ShowWindow(hwnd, 9)  # SW_RESTORE
            wg.SetForegroundWindow(hwnd)
        elif action == "minimize":
            wg.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        elif action == "restore":
            wg.ShowWindow(hwnd, 9)  # SW_RESTORE
        elif action == "move_resize":
            wg.MoveWindow(hwnd, int(x), int(y), int(width), int(height), True)
        else:
            raise ValueError(f"不支持的窗口动作: {action}")
        info = self._window_info(hwnd)
        return {"rect": info["rect"], "foreground": info["foreground"]}


    def launch_app(self, exe: str = "", args: Optional[List[str]] = None,
                   **kwargs) -> Dict[str, Any]:
        import subprocess
        cmd = [str(exe)] + [str(a) for a in (args or [])]
        proc = subprocess.Popen(cmd)
        time.sleep(1.0)
        return {"pid": proc.pid, "window_id": 0}


    # ---------------- 安全探测 ----------------
    def security_probe(self, window_id: int = 0, **kwargs) -> Dict[str, Any]:
        locked = False
        secure_desktop = False
        try:
            user32 = ctypes.windll.user32
            # 输入桌面句柄名称判断是否安全桌面
            desktop = user32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
            buf = ctypes.create_unicode_buffer(256)
            needed = ctypes.c_ulong()
            user32.GetUserObjectInformationW(
                desktop, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed))
            name = buf.value or ""
            secure_desktop = name.lower() in ("winlogon", "screensaver")
            locked = locked or secure_desktop
        except Exception:
            pass
        elevated = False
        try:
            if window_id:
                info = self._window_info(int(window_id))
                elevated = bool(info.get("elevated"))
        except Exception:
            pass
        return {
            "elevated": elevated,
            "locked": bool(locked),
            "secure_desktop": bool(secure_desktop),
            "integrity_level": "high" if elevated else "medium",
        }


    def shutdown(self, **kwargs) -> Dict[str, Any]:
        return {"bye": True}
