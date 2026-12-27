"""辅助进程（L3，独立可执行体）子包。

设计约束（设计稿第二章）：
- 与主进程通过 stdio 按行 JSON 通信；stdout 只走协议，日志一律 stderr
- 父进程 stdin 关闭（EOF）即自退出，杜绝僵尸进程
- 必须是同一登录会话、同一桌面的普通权限交互进程（不能是服务）
- 启动即设 Per-Monitor V2 DPI 感知，并线程级复核

模块：
- main.py        入口：stdio JSON 循环 + 后端选择 + EOF 自退
- stub_helper.py 替身辅助进程（回放录制序列），供无 Windows 桌面的 CI 跑协议测试
- windows_uia.py Windows UIA COM 后端（comtypes/pywin32/Pillow 可选依赖，缺失即降级）
"""

__all__ = ["main", "stub_helper", "windows_uia"]
