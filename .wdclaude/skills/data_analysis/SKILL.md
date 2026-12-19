---
name: data_analysis
description: 数据分析技能。读取 CSV、Excel、JSON 数据并做清洗、统计、对比、趋势与可视化，输出量化结论。触发词：分析数据、数据分析、统计、报表、对比、趋势、Excel、CSV、可视化、占比。
---

# Skill: data_analysis（分析数据）

## 目标
对用户提供的数据文件给出可追溯的量化结论，而不是感觉式描述。

## 执行流程

### 第 1 步：拿到数据
- Excel：调用 `<excel_view path="绝对路径"/>`
- CSV / JSON / 文本：调用 `<file_view path="绝对路径"/>`
- 用户未给数据时先明确要文件路径或字段结构，不要凭空编造

### 第 2 步：用 Python 计算（必须）
把脚本写到 `D:/AI/WDClaude/.wdclaude/tmp_output/analyze_<name>.py`，再用 `<bash>` 运行，
禁止口算与猜测。脚本内显式打印：
- 行数、列名、缺失值统计、异常值处理方式
- 分组聚合结果、同比 / 环比、占比
图表用 matplotlib 保存 PNG 到 `D:/AI/WDClaude/.wdclaude/tmp_output/`；
中文字体设置 `plt.rcParams['font.sans-serif'] = ['Microsoft YaHei']`，避免方块字。

### 第 3 步：输出报告
固定结构：
1. 核心结论（不超过 3 条，每条一句话并带数字）
2. 数据表（Markdown）
3. 图表路径（若有）
4. 口径说明：样本范围、缺失值处理、异常值判定

## 禁忌
- 严禁编造数字或"假设数据"
- 每条结论必须能追溯到脚本输出
