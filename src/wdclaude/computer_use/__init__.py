"""Computer Use 子包（路线 B：自研 Windows UIA + 截屏辅助进程）。

模块划分（对应设计稿第八章）：
- observe.py    观测压缩、增量对比、ref 表生命周期、截图降采样与裁剪
- approval.py   授权状态机、授予记录、拒绝清单、破坏性分类、审计脱敏
- transport.py  辅助进程客户端（启动/握手/按行 JSON/超时/看门狗/重连）
- provider.py   工具提供者（工具描述、参数校验、执行调度、步数限制与断路）
- helper/       辅助进程侧（UIA COM 封装、窗口枚举、DPI、截屏、输入注入、能力自检）

约束：本包默认不参与主流程。只有 config.yaml 的 computer_use.enabled=true
且工具注册表 bootstrap 之后才会被装配，关闭时与现有功能完全等价。
"""

__all__ = [
    "observe",
    "approval",
    "transport",
    "provider",
]
