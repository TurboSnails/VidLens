模式：快速。理由：只改文档头部的两行（分析时间的时区、新增分析模型），以及报告渲染接口的一个可选参数；不改错误码、API、任务数据格式和网页逻辑。一句话目标：报告里的分析时间与网页一致，都是本机时间；报告里能看出用的是哪个分析模型。

## Why

- **分析时间对不上**：流水线把 UTC 时间传给报告渲染，`report/markdown.py` 直接格式化，没有换成本机时区。网页任务列表用的是本机时间。在 UTC+4 的机器上，报告比网页早 4 小时，例如网页显示 18:55，报告显示 14:55。
- **看不出分析模型**：add-llm-providers 之后，任务可以选 Codex、Gemini 或 Claude，但报告头部没写用的是哪个。下载的 Markdown 离开网页后无从判断，也不方便比较不同模型的结果。

## What Changes

- **分析时间**：带时区的时间先换成本机时区再格式化，格式仍为 `YYYY-MM-DD HH:MM`。不带时区的时间按原样格式化，兼容现有调用。
- **分析模型**：在「分析时间」下面新增一行「分析模型」，由流水线按任务的分析模型生成：
  - Codex：「Codex」；配置了 `VIDLENS_CODEX_MODEL` 时写成「Codex（模型名）」。
  - Gemini：「Gemini（gemini-3.8-flash）」，即实际配置的模型名。
  - Claude：「Claude（claude-opus-5-5）」，即实际配置的模型名。
- **接口**：`ReportRenderer.render` 新增可选参数 `analyzed_by: str | None = None`。不传时不输出这一行。

## 明确不做

- 不改网页显示时间的方式（网页已经用本机时间）。
- 不改已生成的报告。重试或重新生成后，报告才会带上新格式。
- 不从 Codex 输出里解析实际使用的模型名。未配置模型时只写「Codex」。

## Capabilities

### Modified Capabilities

- `report-generation`：「固定头部」需求明确分析时间用本机时区，并新增分析模型。

## Impact

- 代码：
  - `stages.py`：契约，`render` 新增可选参数。
  - `report/markdown.py`、`jobs/pipeline.py`。
  - 测试替身中的 `render`。
- 兼容：新参数可选，默认值不改变现有输出。
