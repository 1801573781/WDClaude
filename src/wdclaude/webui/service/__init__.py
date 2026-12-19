"""WebUI 服务层。

模块清单：
- ``event_bus``         会话事件总线（队列 + 环形历史 + 日志）
- ``interrupt_service`` 会话级中断与全局串行闸门
- ``agent_runtime``     QueryLoop 包装，7 回调 -> 事件
- ``session_manager``   会话注册表与空闲回收
- ``command_service``   斜杠命令结构化服务
- ``artifact_service``  产物读取与分发
- ``project_service``   项目根与文件只读浏览
"""

__all__ = []
