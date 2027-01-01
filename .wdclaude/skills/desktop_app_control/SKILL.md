---
name: desktop_app_control
description: 操作 Windows 桌面任意应用（Computer Use）。提供通道优先级、铁律、失败对策与 Notepad++ 实测案例。触发词：操作某个app、打开xxx写一行、在app里输入、填表、点击按钮、记事本、notepad++、浏览器、WPS、Excel、Word、微信、文件管理器、桌面软件、桌面自动化、GUI 自动化、帮我点一下、帮我输入、在界面里写、在xx里做xx、computer use、cua、cua_observe、cua_click、cua_type_text、cua_invoke。
---

# Skill: desktop_app_control（桌面应用操作协议）

这份技能约束的是**操作任何 Windows 桌面应用的决策顺序与纪律**，不是某个应用的专用配方。
Notepad++ 只是文末的案例。遇到任何 app，都按本协议走。

## 一、铁律（违反必废）

1. **先观察，后动作**：任何动作前先 `cua_list_windows` / `cua_observe` 拿最新 ref，不得复用上一轮 ref。
2. **失败两次即停**：同一失败动作不得连续第三次。停下来重新观察，换通道。
3. **不用跨进程指针写文本**：`WM_SETTEXT` / `SCI_SETTEXT` 的字符串指针只在当前进程有效，跨进程会乱码或让目标崩溃。文本一律走剪贴板或 UIA。
4. **前台焦点不可靠**：Chrome 等随时会抢走焦点。能不用按键就不用按键；非要用必须 `GetForegroundWindow` 确认。
5. **动作后必回读**：用控件值、文本长度、标题栏星号、状态栏文本确认结果，不靠“我以为成功了”。
6. **参数写全**：每次工具调用逐项检查必填参数，不得输出空 `{}`。

## 二、通道优先级（从高到低，能用高的绝不用低的）

| 优先级 | 通道 | 依赖焦点 | 适用 | 用法 |
|---|---|---|---|---|
| 1 | UIA ValuePattern.SetValue | 否 | 标准 Edit、输入框 | 观察拿 ref → `cua_set_value` |
| 2 | UIA Invoke | 否 | 按钮、菜单项、工具栏 | 观察拿 ref → `cua_invoke` |
| 3 | UIA Select / Toggle / Scroll | 否 | Tab、复选框、列表、滚动 | `cua_select` / `cua_toggle` / `cua_scroll` |
| 4 | 剪贴板 + WM_PASTE | 否（目标线程读剪贴板） | Scintilla、富文本编辑器、无 UIA 的 Edit | `Set-Clipboard` + `PostMessage(h, 0x0302, 0, 0)` |
| 5 | 坐标点击 cua_click | 是（需前台） | 仅当 UIA 无节点时，最后手段 | 观察截图 → 点击坐标 |
| 6 | SendKeys / AppActivate | 是 | 兜底 | AppActivate 传 PID（不是 HWND），切换后回读标题确认 |

**关键认知**：WinForms / WPF / UWP / Office / 多数 Electron 应用都暴露 UIA，前 3 条就能完成绝大多数操作，完全不需要前台焦点。失败的典型案例几乎都是越级用了第 5、6 条。

## 三、通用操作流程（6 步）

1. **定位窗口**：`Get-Process`（PID、MainWindowHandle）或 `cua_list_windows`（窗口 id、进程）。
2. **侦察界面**：`cua_observe` 看 UIA 树，记录控件类型和 ref；找输入区时同时看控件类名和可见性。
3. **选通道**：能用 UIA Invoke / ValuePattern 就直接用（最高优先级）。不能用再降级。
4. **执行动作**：一次只做一个语义动作，等结果。
5. **回读验证**：读取标题、长度、控件值，确认前后变化符合预期。
6. **收尾**：报告做了什么，说明有无副作用（如临时崩溃需重启或误操作已撤销）。

## 四、常见失败与对策（实测）

| 症状 | 根因 | 对策 |
|---|---|---|
| `cua_key` / `cua_type_text` 报“目标窗口不在前台” | 前台被抢 | 改用 UIA Invoke 或窗口消息；不要反复激活 |
| `WM_SETTEXT` / `SCI_SETTEXT` 乱码或目标进程崩溃 | 字符串指针跨进程无效 | 改用剪贴板 + `WM_PASTE` |
| `AppActivate(HWND)` 返回 False | 它要的是 **PID** 不是 HWND | `Get-Process` 取 Id 再传 |
| 粘贴打到错误的文件标签 | 未确认活动标签页/活动控件 | 动作前确认当前 TabItem 或可见 Scintilla |
| 找到的编辑控件的长度是 0 或乱码 | 打到了隐藏的旧控件 | 过滤：`IsWindowVisible` + 宽度 > 500 |
| `cua_type_text` 报“缺少参数” | 自己输出空参数 `{}` | 失败两次后停下来重新组织参数 |

## 五、案例：Notepad++ 写一行字（已实测，6 步一次过）

1. `Get-Process notepad++` → 拿 `Id`、`MainWindowHandle`。
2. `cua_observe` 拿 ref；工具栏中第一个带 `invoke` 的 ButtonControl 就是“新建”。
3. `cua_invoke` 该 ref → 观察标题变为「新文件N」、状态栏「长度: 0」。
4. `Set-Clipboard -Value '要写的文本'`（Unicode 安全，中文逗号没问题）。
5. 枚举子窗口，取**可见**且宽度 > 500 的 `Scintilla`：
   - 隐藏的那个是旧标签页的，用它会写到错误文件。
   - 若打开着多标签，先确认活动标签（UIA 树里 Pane 的文本即当前编辑区内容）。
6. `PostMessage(scintilla, 0x0302, 0, 0)`（WM_PASTE）→ 回读 `SCI_GETLENGTH(2006)` 非 0，标题出现 `*`，UIA Pane 文本与期望一致。

## 六、何时放弃并如实汇报

- 纯自绘界面（游戏、远程桌面、部分专业软件）导致 UIA 树无节点、CSharp 消息也无从下手；
- 连续两条通道失败；
- 高权限窗口、密码框、UAC 提示。
→ 立即停止，告诉用户需要手动作业，不要硬凑、不要反复重试。

## 七、案例：浏览器切换/激活指定标签页（Chrome 实测，含踩坑教训）

**目标**：把已打开的某个标签页（例如 WorkBuddy）切到前台。

**可靠通道（一次过）：UIA TabItem + SelectionItemPattern**
```powershell
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$chromeHwnd)
$cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::TabItem)
$tabs = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
$target = $tabs | Where-Object { $_.Current.Name -like "*WorkBuddy*" } | Select-Object -First 1
$sel = $null
[void]$target.TryGetCurrentPattern(
    [System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$sel)
$sel.Select()                       # 按名称精确选中，不依赖坐标
```
验证方式：`GetWindowText(hwnd)` 读标题（如 `WorkBuddy - Google Chrome`）+ 遍历 TabItem 看 `IsSelected`。

**关键教训（本次全部踩过）：**
1. **cua_observe 的 UIA 树看不到 Chrome 标签页**：摘要里只有“新标签页”按钮和若干空 Pane，`cua_query_elements` 按名称搜 TabItem 必然搜不到。不要据此断定“标签页不存在”——改用上面的 `FromHandle` + `FindAll(TabItem)` 自写枚举（实测能列出全部 10 个标签及标题）。
2. **cua_key 的按键注入对 Chrome 不生效**：`ctrl+6`、`ctrl+shift+t`、`esc` 全部返回 `changed=false`，标签页毫无变化。Chrome 用 SendInput 的合成键经常被拒，必须改走 UIA 的 `SelectionItemPattern.Select()`，或 PowerShell `keybd_event` 在确认前台后发送。
3. **绝不靠坐标点击浏览器标签栏**：Chrome 标签页带关闭按钮（x）且排版随标题长度变化，估算坐标极易点中关闭按钮。本次就把 WorkBuddy 标签点关了。坐标点击仅在 UIA 完全无节点时才用，且要先在截图里确认目标不是“关闭”区域。
4. **误关标签后的补救**：Ctrl+Shift+T（`keybd_event` 发 0x11+0x10+0x54）可恢复最近关闭的标签；恢复后要重新枚举 TabItem，确认它回来且 `selected=True`，再汇报。
5. **先枚举再下结论**：发现列表数量变化（10 -> 9）要立刻对比前后名单，定位到“少了谁”，而不是继续在错误方向上试。

**浏览器操作决策顺序（固定）：**
- 定位浏览器窗口：`cua_list_windows` 找 chrome.exe 主窗口（可能有多个，每个对应一个窗口）
- 枚举标签：UIA `FindAll(TabItem)`，打印全部 Name + IsSelected
- 目标匹配：按标题子串匹配（不要求完整标题，Chrome 会给长标题加“ - 闲置标签页 - 已释放 xx MB”后缀）
- 激活：`SelectionItemPattern.Select()`；如需整窗置前，再 `SetForegroundWindow(hwnd)` 并回读标题确认

## 八、批量序列操作与 PowerShell UIA 脚本（通用原则）

当任务包含多步连续输入（连续按键、连续点按钮、连续填表）时，逐键调用工具会拉长轮次，并放大中途误判。原则：

1. **先摸清语义，再批量操作**
   - 任何应用都可能有反直觉语义（计算器的运算符优先级与百分比键含义、文本编辑器的自动缩进、表格软件的引用方式）。先用一次试操作、设置或文档确认语义，再执行完整序列。
   - 每一步后回读关键控件，不靠“我以为成功了”。

2. **同一窗口的连续动作，优先一个 UIA 脚本**
   - 观察一次拿控件名称/类型，然后用 PowerShell UIA `InvokePattern.Invoke()` 在一个脚本里完成全部按键/点击，并在脚本内每步后读取关键控件文本做断言。
   - 批量脚本与 `cua_invoke` 走同一 UIA 通道，不是绕过 Computer Use；但必须自带“每步后回读”，否则整串动作可能落到错误状态。
   - 避免每步都做一次全量 `cua_observe`；只在需要新 ref 时观察。

3. **二态开关要有目标，不要来回试**
   - 对“打开/关闭”同一个面板的按钮，第一次观察其当前态；若打开后目标不在其中，直接关闭并记录，不要再次打开。
   - 同一动作第二次无效时，停止重复，重新观察或换通道。

4. **PowerShell 编码坑（Windows 本地脚本必看）**
   - `powershell -File xxx.ps1` 在 Windows PowerShell 5.1 下可能按系统代码页（GBK）读取 UTF-8 文件，中文会变乱码并导致语法错误。
   - 解决：脚本正文只写 ASCII；需要匹配中文控件名时用 `[char]0xXXXX` 拼字符串，或显式以 UTF-8 重写脚本文件。
   - 这是执行环境问题，不是 UIA 通道问题；遇到语法错先改编码，不要在中文上反复试。

5. **轮次预算参考**
   - 单窗口单任务：窗口定位 + 一次 observe + 一个批量脚本 + 汇报，通常即可。
   - 超过 6 轮仍在同一窗口打转，停下来复盘策略，而不是继续重复。

### 反例：Windows 计算器计算 1/3 + 1/6 + 20%（已踩坑）
- 错误做法：逐键多轮调用；先输 `1÷3+1÷6`（标准模式不遵循优先级）；再输 `+20%`（% 键是相对前值的百分比）。
- 正确做法：先确认语义 → 1÷3= 存入记忆，1÷6= 存入记忆，记忆累加得 0.5，再 `+ 0.2 =` 得 0.7 → 单脚本完成并回读“显示为 0.7”。
