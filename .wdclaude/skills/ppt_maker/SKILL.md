---
name: ppt_maker
description: 制作PPT技能。用 python-pptx 生成可编辑的演示文稿，或输出逐页讲稿。触发词：制作PPT、PPT、幻灯片、演示文稿、slide、汇报材料、做汇报。
---

# Skill: ppt_maker（制作PPT）

## 执行流程

### 第 1 步：先给大纲
输出每页标题与要点（标题不超过 20 字，每页要点不超过 5 条、每条不超过 20 字），
说明页数与主题。

### 第 2 步：生成 pptx
- 脚本写入 `D:/AI/WDClaude/.wdclaude/tmp_output/make_ppt_<name>.py`
- 使用 `python-pptx`（缺失时先 `pip install python-pptx`）
- 输出文件：`D:/AI/WDClaude/.wdclaude/tmp_output/<name>.pptx`
- 用 `<bash>` 运行脚本，报告生成的绝对路径

### 第 3 步：版式规则
- 结构：标题页 + 目录页 + 内容页 + 结束页
- 内容页字号不小于 18，标题 28-32，统一一套配色（深色标题 + 浅底）
- 每页只讲一个观点，禁止整段文字堆砌
- 要点用项目符号，禁止出现"待补充"

## 降级
若环境无法安装或运行 python-pptx，改为输出逐页讲稿（Markdown，标注页号与要点），
并明确说明未生成 pptx 文件。

## 禁忌
- 不要声称已生成 pptx 而实际没有落盘
