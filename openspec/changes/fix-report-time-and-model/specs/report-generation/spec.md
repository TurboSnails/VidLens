## MODIFIED Requirements

### Requirement: 固定头部
每份文档 SHALL 以视频标题为一级标题，随后给出：平台、作者、时长（mm:ss 或 h:mm:ss）、原链接、分析时间（本机时区，`YYYY-MM-DD HH:MM`）、分析模型（如「Codex」「Gemini（gemini-3.8-flash）」「Claude（claude-opus-5-5）」）、类型判定（中文名 + 百分比置信度）、建议结论（中文 + 理由）。来源为本地文件时，SHALL 以「来源文件：<文件名>」代替「原链接」，平台显示「本地文件」，作者未知时显示「（未知）」。

#### Scenario: 头部内容
- **WHEN** 生成一份项目型文档
- **THEN** 头部包含上述全部字段，类型显示为「项目型（置信度 87%）」这样的形式

#### Scenario: 本地文件头部
- **WHEN** 为上传的 `产品演示.mp4` 生成文档
- **THEN** 头部显示「平台：本地文件」「来源文件：产品演示.mp4」，不出现「原链接」，文档中的时间戳为纯文本

#### Scenario: 分析时间用本机时区
- **WHEN** 本机时区为 UTC+4，分析在 UTC 2026-12-19 14:55 完成
- **THEN** 头部显示「分析时间：2026-12-19 18:55」，与网页任务列表的时间一致

#### Scenario: 头部写明分析模型
- **WHEN** 任务使用 Gemini 分析，配置的 Gemini 模型为 `gemini-3.8-flash`
- **THEN** 头部在分析时间之后显示「分析模型：Gemini（gemini-3.8-flash）」
