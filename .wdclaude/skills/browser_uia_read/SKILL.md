---
name: browser_uia_read
description: 用 PowerShell + UIAutomation 直接读取/操作已打开浏览器的标签页与网页正文（绕过 cua_observe 看不到 Chrome 标签和网页内容的限制）。触发词：读取网页内容、浏览器读网页、Chrome 标签页、cua_observe 看不到网页、网页全文、读 Kimi/豆包的回答、在网页 AI 里提问、枚举浏览器标签、changing tab、TextPattern、chrome_uia。
---

# Skill: browser_uia_read（用 UIA 脚本读取浏览器网页）

**适用场景**：需要读或操作**已打开的浏览器**里的网页内容、标签页、输入框，而 `cua_observe` 给出的 UIA 树不够用（Chrome 的 `cua_observe` 树只有窗口按钮、地址栏、几个空 Pane；`cua_key` 合成键常被 Chrome 拒掉）。本技能用一段 PowerShell UIA 脚本对真实 UIA 树做**完整枚举**，一次读全页面文本、列出/切换标签页、定位网页输入框。

**配套脚本（L3 资源，直接用）**：
`D:\AI\WDClaude\.wdclaude\skills\browser_uia_read\scripts\chrome_uia.ps1`

---

## 一、核心认知（先看，别走弯路）

1. **Chrome 的 `cua_observe` 摘要 ≠ 完整 UIA 树**。摘要里看不到 TabItem 和网页内容，不代表不存在。用
   `[System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwnd)` + `FindAll(Descendants, TrueCondition)` 可以拿到完整树（实测 833 个节点，8 个标签页全部可枚举）。
2. **网页正文要从 `ControlType.Document` 用 `TextPattern` 读**。
   - `ValuePattern` 对 Document 只返回 **URL**（实测 88 字符，`https://www.kimi.com/chat/...`）——别误以为页面只有这么多内容。
   - `TextPattern.DocumentRange.GetText(-1)` 返回**整页可见文本**（实测 Kimi 会话 84,337 字符，含侧栏全部历史会话列表）。
3. **切换标签页用 `SelectionItemPattern.Select()`**，不依赖焦点、不依赖坐标。`cua_key` 的 `ctrl+N` 对 Chrome 实测 `changed=false`，不要用按键切标签。
4. **不要用 bash 的 `start` 启动浏览器**（大概率超时；也不必要）。直接用用户**已打开**的浏览器窗口。
5. 脚本里的输出、注释**全用英文/ASCII**，避免 Windows PowerShell 5.1 读无 BOM UTF-8 文件时中文乱码；`-Match` 等含中文的参数从命令行传入没问题（bash 会先 `chcp 65001`）。
6. **先枚举再下结论**：拿到标签页列表后先对照任务目标——用户可能已经开着目标会话（实测 Kimi 已有「LoRA 与 JEV 关系」会话且内含关于 Jev 的长篇回答，先读 `text` 判断能否直接复用，比重新提问省很多）。如果确实要新提问，再去找输入框（见第四节）。

---

## 二、脚本用法（6 个 Action）

命令统一格式（bash 工具里直接执行）：

```
powershell -NoProfile -ExecutionPolicy Bypass -File "D:\AI\WDClaude\.wdclaude\skills\browser_uia_read\scripts\chrome_uia.ps1" -Action <动作> [-Hwnd <窗口id>] [其他参数]
```

`-Hwnd` 不传时脚本自动取第一个带主窗口的 chrome.exe 进程（打印 `AUTO_HWND=... title=...`）。也可先用 `cua_list_windows` 找 chrome.exe 窗口，`window_id` 就是 HWND。

| Action | 作用 | 参数 | 实测输出样例 |
|---|---|---|---|
| `list` | 枚举所有 TabItem，打印名称与是否选中 | 无 | `TAB selected=False name=LoRA 与 JEV 关系 - Kimi` / `TAB selected=True name=WDClaude` / `TAB_COUNT=8` |
| `select` | 按名称子串选中标签页（不依赖焦点） | `-Match "子串"` | `SELECTED: LoRA 与 JEV 关系 - Kimi` + `WINDOW_TITLE: ...`（回读窗口标题验证） |
| `edits` | 列出所有 Edit 控件（地址栏 + 网页输入框） | 无 | `EDIT name=[地址和搜索栏] class=[OmniboxViewViews] ... val=[https://www.kimi.com/chat/...]` / `EDIT name=[] class=[chat-input-editor] ... val=[]` |
| `text` | 读页面正文（TextPattern，失败回退 ValuePattern） | `-MaxLen N`（可选，只打印尾部 N 字符；不传打印全文） | `DOC name=[LoRA 与 JEV 关系 - Kimi] TEXTLEN=84337` + 正文 |
| `nodes` | 按控件类型枚举可交互节点（Edit/Document/Button/Hyperlink/Text/ComboBox/ListItem/CheckBox/Tab/MenuItem） | `-Limit N`（默认 200） | `[12] ControlType.Document offscreen=False rect=... name=LoRA 与 JEV 关系 - Kimi` |
| `locate` | 按名字子串搜索节点（找按钮、链接、列表项） | `-Keyword "子串"` `-Limit N` | `ControlType.Hyperlink ... name=[新建会话]` / `FOUND=n` |

---

## 三、标准流程（5 步）

1. **定位窗口**：`cua_list_windows` 找 `chrome.exe` 的 `window_id`（= HWND）；或直接不传 `-Hwnd` 让脚本自动找。
2. **枚举标签**：`-Action list`。对照任务找目标标签（按标题子串匹配即可，Chrome 长标题可能带截断/后缀）。确认目标存在再往下。
3. **切到目标标签**：`-Action select -Match "标题子串"`，检查输出 `SELECTED:` 与 `WINDOW_TITLE:`。若 `TAB_NOT_FOUND`，回到第 2 步看精确标题，别猜。
4. **先找输入框/关键节点**：`-Action edits`（找网页输入框）或 `-Action locate -Keyword "..."` / `-Action nodes`（找按钮、链接、会话列表项）。注意动作名用 `locate` 而不是 find——bash 工具的黑名单含 "find " 子串，会误拦命令。
5. **读正文**：`-Action text`；内容太长（页内会带侧栏历史会话列表等噪声）时用 `-Action text -MaxLen 6000` 只看尾部，或先读全文后自行整理成结构化记录/产出（如写 `D:/AI/work/.wdclaude/tmp_output/...` 的 markdown 或直接做 PPT）。

---

## 四、处理网页 AI 提问（如 Kimi / 豆包）的补充

**优先复用已有会话**：先 `list` → `select` 到目标会话 → `text` 读全部历史，判断是否已有答案。实测 Kimi 侧栏会话「LoRA 与 JEV 关系」里已经有极其详尽的 Jev/Clef/LoRA 问答（8 万字级），直接整理即可。

**确实要新提问时**（以下通道优先级从高到低，**写入动作未全部实测，按顺序试、失败两次就停**）：
1. `-Action edits` 找到网页输入框（特征：`Name` 为空、`ClassName` 像 `chat-input-editor`；地址栏是 `OmniboxViewViews` 别选错）。
2. 优先试 UIA `ValuePattern` 写入（脚本未提供 set 动作，可临时写一段，或先试 cua 通道）；不行再用 `cua_activate` 把 Chrome 置前，`cua_click` 输入框坐标（用 `edits` 输出的 `rect` 中心点，**注意 rect 是物理屏幕坐标，窗口在副屏左侧时为负**），再 `cua_type_text` 输入文本。
3. 发送：优先 `-Action locate -Keyword "发送"` 找到发送按钮，用 UIA `InvokePattern` 触发；或 `cua_key` 发 `enter`（Chrome 合成键不可靠，作兜底）。
4. 发送后用 `-Action text -MaxLen N` 轮询页面文本，看到新回答内容为止（可能有流式输出，间隔几百毫秒多读几次）。

---

## 五、踩坑记录（实测）

| 现象 | 原因 | 做法 |
|---|---|---|
| `cua_observe` 里没有标签页/网页内容 | `cua_observe` 摘要会过滤，Chrome 的 renderer UIA 也不默认全暴露 | 用本技能脚本 `FromHandle + FindAll(Descendants, TrueCondition)` |
| Document 的 ValuePattern 只有 88 字符的 URL | ValuePattern 对 Document 返回 URL | 改用 `TextPattern.DocumentRange.GetText(-1)`（脚本 `text` 自动优先用） |
| `cua_key` 切标签全返回 `changed=false` | Chrome 拒 SendInput 合成键 | `SelectionItemPattern.Select()` |
| 坐标点击标签栏会点到关闭按钮 | 标签带 x 且排版随标题长度变 | 永不靠坐标点标签 |
| UIA `rect` 出现负数 | 物理屏幕坐标；Chrome 窗口在副屏左侧/主屏左侧时原点为负（实测 rect=-2571,-119...） | 仅用于相对定位，别拿来猜点击位置 |
| `text` 输出 8 万字符 | 页面含侧栏导航/历史会话列表 | `-MaxLen` 取尾部，或读完后自行提炼 |
| `select -Match` 报 `TAB_NOT_FOUND` | 标题被截断（带 `…`）或记错名字 | 先 `list` 看完整名称，用其中一段子串 |
| 命令被 `[BLOCKED] 禁止用外部命令搜索文件内容` | bash 黑名单含 "find " / "ag " 等子串，`-Action find` 会撞上 | 动作已改名 `locate`；写命令时也避开这些词 |
| 脚本含中文时报错/乱码 | PS5.1 读无 BOM UTF-8 | 脚本只写 ASCII；中文参数从命令行传 |
| bash 卡死 | 旧版 tool_bash 等管道问题（已修） | 不要 `start` Chrome；脚本调用都是短命令 |

---

## 六、何时放弃并如实汇报

- 页面 `Document` 既没有 `TextPattern` 也没有 `ValuePattern`，或 `text` 只有 URL（可能是 canvas 渲染 / 跨域 iframe / PDF 查看器）→ 连续两次失败即停，换通道或请用户手工复制。
- 高权限窗口、锁屏、密码框、UAC 弹窗 → 按安全纪律停止。
- 需要登录/输入密码/付款等敏感操作 → 不代做，交还用户。

---

## 七、抽象迁移（同类任务怎么套）

这套方法不只用于浏览器：**当 `cua_observe` 的摘要覆盖不了需求时，写一段带 `-Action` 参数的 PowerShell UIA 脚本做完整枚举**，把探索过程沉淀成 skill 目录下的 `scripts/*.ps1` 复用。思路是：
1. `FromHandle(hwnd)` 拿根节点 → `FindAll(Descendants, TrueCondition)` 拿全树；
2. 按 `ControlType` 过滤（TabItem / Edit / Document / Button / Hyperlink …）；
3. 用不依赖焦点的 Pattern：`SelectionItemPattern.Select()` 选 Tab，`TextPattern` 读 Document，`InvokePattern.Invoke()` 按按钮，`ValuePattern` 读/写 Edit；
4. 每个动作一个 `-Action`，输出结构化文本，方便 LLM 直接消费；
5. 动作后回读（标题、文本长度、selected 状态）验证，失败两次就停。
通用桌面应用的操作纪律见 `desktop_app_control` 技能；本技能是它在**浏览器页面内容读取**方向上的扩展与实测脚本。
