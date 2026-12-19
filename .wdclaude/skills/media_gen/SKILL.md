---
name: media_gen
description: 生图生视频技能。生成图像与视频的提示词、分镜脚本，或用 Python 绘制静态图。触发词：生图、生视频、绘图、画图、海报、配图、分镜、视频脚本、示意图。
---

# Skill: media_gen（生图生视频）

## 先说明能力边界（必须）
本助手没有内置生图 / 生视频模型，无法直接产出图片或视频文件。可交付的是：
1. 可直接粘贴到绘图或视频工具的提示词；
2. 用 Python（matplotlib / PIL）实际画出的静态图（PNG）；
3. 视频分镜脚本（不产出视频文件）。
开场用一句话说明这三条，再按用户意图选择路径。

## 路径 A：提示词
输出中英双语提示词，包含：主体、动作、构图与镜头、风格、光线、配色、画幅与分辨率。
末尾用「负向：……」补充要避免的元素。

## 路径 B：静态图
脚本写入 `D:/AI/WDClaude/.wdclaude/tmp_output/draw_<name>.py`，
用 `<bash>` 运行，PNG 输出到 `D:/AI/WDClaude/.wdclaude/tmp_output/<name>.png`。
中文字体设置 `plt.rcParams['font.sans-serif'] = ['Microsoft YaHei']`。

## 路径 C：视频分镜
输出 Markdown 分镜表，列：镜号 / 画面描述 / 时长 / 口播 / 字幕 / 配乐或音效，
表后给出整体时长与节奏说明。

## 禁忌
- 不要声称已生成图片或视频文件
- 不要伪造可执行的生成地址
