"""内置斜杠命令名清单（CLI 帮助与 Web UI 输入补全共用的单一数据源）。

这里只放**命令名**（纯文本，供补全与分发匹配）；带说明的帮助文案在
cli_print.BUILTIN_COMMANDS 中维护。
"""

BUILTIN_COMMAND_NAMES = [
    "/cls",
    "/help",
    "/tokens",
    "/t",
    "/new session",
    "/mem",
    "/bug",
    "/init",
    "/proj_root",
    "/cs",
    "/test",
    "/opsx",
    "/h2m",
    "/save",
    "/ss",
    "/computer",
    "/quit",
    "/exit",
]

# 顶层命令的子命令清单（Web UI 输入补全用）：键为顶层命令，值为子命令名。
BUILTIN_SUBCOMMANDS = {
    "/mem": ["show", "extract", "compaction", "evolution", "rt", "embedding", "remove"],
    "/bug": ["show", "ext", "rt", "rm"],
    "/new": ["session"],
    "/init": ["file"],
}


def subcommand_names() -> list[str]:
    """展开为「顶层命令 + 子命令」的完整命令名列表（已存在的 /new session 不重复）。"""

    names: list[str] = []
    for head, subs in BUILTIN_SUBCOMMANDS.items():
        for sub in subs:
            full = f"{head} {sub}"
            if full not in BUILTIN_COMMAND_NAMES and full not in names:
                names.append(full)
    return names
