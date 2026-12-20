---
name: media_gen
description: 生图生视频技能。调用 MiniMax 模型实际生成图片或视频文件。触发词：生图、生视频、绘图、画图、海报、配图、分镜、视频脚本、短视频、生成一段视频。
---

# Skill: media_gen（生图生视频）

本助手已接入 MiniMax 生图 / 生视频模型，可以**真正产出生图片与视频文件**（落到 `.wdclaude/tmp_output/`）。

## 能力与工具

| 需求 | 工具 | 说明 |
|------|------|------|
| 生成图片 | `<image_generate prompt="..." aspect_ratio="16:9" area="2K" n="1" output_path="绝对路径"/>` | 同步返回，图片落盘 |
| 生成视频 | `<video_generate prompt="..." duration="6" resolution="768P" ratio="16:9" output_path="绝对路径"/>` | 异步任务，自动轮询并下载 mp4 落盘 |

工具参数说明：
- `image_generate`：`prompt` 必填；可选 `aspect_ratio`（如 16:9 / 3:4 / 1:1 / auto）、`area`（1K / 2K / 4K）、`size`（宽x高，与上面二选一，不混用）、`n`（1~10）、`output_format`（png / jpeg / webp）、`output_path`（不填默认 `.wdclaude/tmp_output/image_<时间戳>_<序号>.png`）
- `video_generate`：`prompt` 与 `image` 至少填一个（`image` 为首帧图片路径或 URL）；可选 `duration`（4~15 秒，默认 6）、`resolution`（480P / 768P）、`ratio`（16:9 / 9:16 / 1:1 / adaptive 等）、`generate_audio`（true / false）、`output_path`（不填默认 `.wdclaude/tmp_output/video_<时间戳>.mp4`）

## 执行流程（必须遵守）

1. 先根据用户的话提炼出画面描述（prompt）。画面很简单时可直接用用户原话，稍作补充（主体、场景、光线、风格、镜头运动）。
2. 调用对应的工具标签：
   - 用户说"画一张 / 生成一张图 / 海报 / 配图 / 做个封面" → 调用 `image_generate`。
   - 用户说"生成视频 / 短视频 / 视频片段 / 动画" → 调用 `video_generate`（视频耗时约 1~5 分钟，工具本身会轮询等待，期间不要反复输出新的 video_generate）。
3. 等待工具结果。成功后用一句话告诉用户产物路径和规格（结果里都有），并可用 `<view_image path="产物路径"/>` 查看生成的图片确认效果（只对图片有效，视频不要用 view_image）。
4. 失败时把错误原因转述给用户（如余额不足、内容安全拦截、模型不可用），不要伪造成功结果。

## 示例
用户："生成一张夕阳下海边灯塔的图片"
第一轮输出：`<image_generate prompt="夕阳下的海边灯塔，金色余晖洒在海面，灯塔矗立在礁石上，温暖逆光，广角镜头，写实摄影风格，高细节" aspect_ratio="16:9" area="2K"/>`
把工具结果里给出的文件路径告诉用户。

用户："随便生成一段短视频"
第一轮输出：`<video_generate prompt="一只小猫在窗台上伸懒腰，午后阳光洒进来，镜头缓慢推进，生活质感，柔和暖光" duration="6" resolution="768P" ratio="16:9"/>`

## 禁忌
- 不要说"没有内置生图/生视频模型、无法生成"——现在可以生成，必须调用工具
- 不要在没看到工具结果时声称已成功或编造文件路径
- 不要在一次回复里重复调用多个相同的 `video_generate`（极耗时）
