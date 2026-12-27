"""统计当前 Windows 桌面顶层窗口数量（基于 Win32 EnumWindows）。

用途：开发/排查时快速确认当前会话可见的顶层窗口数，
与 Computer Use 的 cua_list_windows 结果做交叉验证。
"""

import ctypes
from ctypes import wintypes

user32 = ctypes.windll.user32

EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _enumerate(filter_visible: bool = False) -> list:
    """枚举顶层窗口，返回 [(hwnd, title), ...]。"""
    result = []

    def _callback(hwnd, _lparam):
        if filter_visible and not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        result.append((hwnd, buf.value))
        return True

    user32.EnumWindows(EnumWindowsProc(_callback), 0)
    return result


def count_top_windows(visible_only: bool = False) -> int:
    """返回顶层窗口数量。visible_only=True 时只统计可见窗口。"""
    return len(_enumerate(filter_visible=visible_only))


def main() -> None:
    all_windows = _enumerate(filter_visible=False)
    visible_windows = _enumerate(filter_visible=True)
    print(f"顶层窗口总数(含不可见): {len(all_windows)}")
    print(f"可见顶层窗口数: {len(visible_windows)}")
    for hwnd, title in visible_windows:
        print(f"  hwnd={hwnd}  title={title or '(无标题)'}")


if __name__ == "__main__":
    main()
