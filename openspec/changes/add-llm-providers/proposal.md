## Why

**模式：标准。** 新增两个外部依赖（Google Gemini SDK、本机 Codex CLI），改动跨后端分析层、任务模型、API 与网页。不涉及支付、认证授权或破坏性数据迁移：老任务没有新字段时按默认值处理。

当前 AI 分析只能用 Claude API，而用户的 Claude Console 组织已被停用，所有任务都停在分析这一步。用户希望改用免费的分析方式，并在网页上按任务选择：

- **Gemini**：用 Google AI Studio 的免费 API key。
- **Codex**：用本机已安装、已用 ChatGPT 账号登录的 `codex` 命令行。
- **Claude**：保留，组织恢复或换凭据后可以继续用。

默认用 Codex。本机已登录，不需要另外配置。

## What Changes

**选择分析模型**
- 新增配置 `VIDLENS_LLM_PROVIDER`（`codex` / `gemini` / `claude`），默认 `codex`。
- 每个任务记录自己的分析模型。网页首页「开始分析」按钮旁新增「分析模型」下拉框，链接任务和上传任务都适用；默认选中配置值。
- 任务失败后，可以换一个分析模型再重试。已完成的下载、转写、截图都会复用，不重做。

**接入方式**
- **Gemini**：通过官方 `google-genai` SDK 调用，模型默认 `gemini-3.8-flash`（免费档可用），可用 `VIDLENS_GEMINI_MODEL` 修改。key 从 `GEMINI_API_KEY` 或 `GOOGLE_API_KEY` 读取，由用户自己写进服务的 env 文件。
- **Codex**：调用本机 `codex exec`，通过 `--image` 附截图，通过 `--output-schema` 约束输出结构。运行时使用只读沙箱、空的临时工作目录，不保存会话，不加载用户的 Codex 配置。模型与推理强度可用 `VIDLENS_CODEX_MODEL`、`VIDLENS_CODEX_EFFORT` 修改。

**共用部分**
- 三个模型共用同一份提示词、同一个结构化结果 `VideoAnalysis`、同一套后处理（截图编号校验、置信度截断）。
- Gemini 和 Codex 的失败沿用现有错误码，说明用中文写明原因和处理办法：缺 key、未登录、免费额度或频率用完、超时、拒答。
- 健康检查列出每个分析模型是否可用以及当前默认是哪个。网页提示只针对默认模型；下拉框里不可用的选项标注「未配置」。
- 任务详情显示本次使用的分析模型。

## 明确不做

- 不做自动切换：某个模型失败时，不会自动改用另一个，由用户在重试时选择。
- 不在 Markdown 文档里写入分析模型名称；文档格式不变。
- 不接入 OpenAI API key 方式；Codex 只走本机 `codex` 命令行的登录态。
- 不在网页或聊天中录入 Gemini key。用户把 key 写进本机 env 文件（权限 600）。
- 不做多个模型的结果对比，也不自动评估结果质量。
- Claude 的调用方式和错误说明不变。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `content-analysis`：
  - 新增「选择分析模型」「Gemini 分析」「Codex 分析」三条需求。
  - Gemini 和 Codex 的失败说明写在各自的需求里。
- `analysis-jobs`：
  - 新增「任务的分析模型」需求：创建、上传、重试时可指定分析模型；健康检查列出各模型状态。
  - 新增「网页选择分析模型」需求。
- `local-service`：新增「常驻服务使用 Gemini 与 Codex」需求，说明 key 的存放方式，以及常驻服务如何找到 `codex`。

## Impact

- **依赖**：新增 `google-genai`。Codex 不新增 Python 依赖，只要求本机能找到 `codex` 命令。
- **代码**：
  - `config.py`、`models.py`（新增 `LlmProvider`、`Job.llm_provider`）
  - `analysis/`：抽出与模型无关的提示词构造；新增 `gemini.py`、`codex.py`；提供 JSON Schema 工具
  - `jobs/pipeline.py`、`jobs/manager.py`、`api/app.py`、`wiring.py`
  - 网页、README
- **兼容**：老任务没有 `llm_provider` 字段，运行时使用配置默认值。`POST /api/jobs/{id}/retry` 不带请求体时行为不变。
- **隐私**：
  - Gemini 免费档的内容会被 Google 用于改进产品。
  - Codex 走用户的 ChatGPT 账号，是否用于训练取决于 ChatGPT「数据控制」中的设置。
  - README 写明这两点。
