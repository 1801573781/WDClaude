"""Browser Use：通过 CDP 操控 Chromium 系浏览器（spec/browser_use_design.md）。

模块划分：
- cdp_client  同步 WebSocket CDP 客户端 + target 管理
- launcher    Chrome 启动与端口探测
- snapshot    Accessibility 树 -> 语义快照 + ref 表
- authz       域名策略、eval/file-url 闸门与限流
- audit       JSONL 审计
- provider    ToolProvider 实现（工具清单、分发、结果格式化）

约束：browser_use.enabled=false 时本包不注册任何提供者，
提示词、解析与分发行为与未引入本功能时逐字一致。
"""
