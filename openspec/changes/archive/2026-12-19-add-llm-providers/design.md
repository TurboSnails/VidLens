## Context

- 分析阶段由 `stages.Analyzer` 协议定义，只有一个实现 `ClaudeAnalyzer`。它把 `prompt.build_user_content()` 构造出的 Anthropic 格式内容块（文字 + base64 图片）发给 Claude，再解析 `VideoAnalysis` 并做后处理。
- 用户的 Claude 组织被停用。本机已安装 `codex-cli 0.177.4`，并用 ChatGPT 账号登录（登录信息在 `~/.codex/auth.json`）。用户还没有 Gemini key。
- 实测 `codex exec`：
  - 带 `--image` 和 `--output-schema`，6 秒返回符合 schema 的 JSON。
  - 加上 `--json` 后，失败时在标准输出给出 `{"type":"turn.failed","error":{"message":...}}` 事件。
  - 未登录时退出码为 1，标准错误为 `Error: Not logged in. Run \`codex login\` or set CODEX_API_KEY.`。
  - 模型不可用时，`turn.failed` 的消息为 `The '<model>' model is not supported when using Codex with a ChatGPT account.`。
- 本次核对 `google-genai 3.12.0`：
  - `Client(api_key=None)` 自动读取 `GEMINI_API_KEY` / `GOOGLE_API_KEY`，两者都设置时 `GOOGLE_API_KEY` 优先。
  - `GenerateContentConfig` 有 `system_instruction`、`response_mime_type`、`response_json_schema`、`max_output_tokens`。
  - 图片用 `types.Part.from_bytes(data=..., mime_type=...)` 传入。
  - 错误类为 `errors.APIError`（含 `code`、`status`、`message`），分为 `ClientError`（4xx）与 `ServerError`（5xx）。
  - 响应含 `prompt_feedback.block_reason` 与 `candidates[].finish_reason`。
  - SDK 文档示例里的模型 ID 是 `gemini-3.8-flash`；官方价格页将它列为免费档可用。
- 常驻服务的 launchd PATH 包含 `node` 所在目录，nvm 安装的 `codex` 也在这个目录里。

## Goals / Non-Goals

**Goals：**
- 支持三种分析模型，每个任务可以单独选择，失败后可以换模型重试。
- 三种模型共用提示词、结构化结果和后处理。
- Gemini 和 Codex 的失败说明清楚，给出处理办法。
- Codex 运行时把权限降到最低，因为转写和截图是不可信输入。

**Non-Goals：** 见 proposal「明确不做」。

## Decisions

### D1 契约：`LlmProvider` 与任务字段
- `models.py` 新增 `LlmProvider(StrEnum)`，取值 `claude`、`gemini`、`codex`；`LLM_PROVIDER_NAMES` 给出显示名「Claude」「Gemini」「Codex」。
- `Job.llm_provider: LlmProvider | None = None`。老任务没有这个字段，读取时为 `None`，运行时用配置默认值。
- `config.py` 新增以下配置：

  | 字段 | 默认值 | 环境变量 |
  | --- | --- | --- |
  | `llm_provider: LlmProvider` | `codex` | `VIDLENS_LLM_PROVIDER` |
  | `gemini_model: str` | `"gemini-3.8-flash"` | `VIDLENS_GEMINI_MODEL` |
  | `codex_model: str \| None` | `None`（用 Codex 的默认模型） | `VIDLENS_CODEX_MODEL` |
  | `codex_effort: str` | `"medium"` | `VIDLENS_CODEX_EFFORT` |
  | `codex_bin: str \| None` | `None`（从 PATH 查找） | `VIDLENS_CODEX_BIN` |
  | `codex_timeout_s: int` | `900` | `VIDLENS_CODEX_TIMEOUT` |

  `VIDLENS_LLM_PROVIDER` 取值非法时，`from_env` 抛 `ValueError`，服务启动失败并提示可选值。
- 现有 `model`、`effort`（`VIDLENS_MODEL`、`VIDLENS_EFFORT`）仍只对 Claude 生效，名称不变，保持兼容。

### D2 与模型无关的提示词
- 提示词内容仍只在 `prompt.build_user_content()` 中定义一次。这个文件不改，Claude 的请求逐字节不变。
- 新增 `analysis/parts.py`：`to_prompt_parts(blocks)` 把内容块按原顺序转成 `TextPart(text)` 与 `ImagePart(data, media_type)`。图片数据从内容块的 base64 解码得到。
- Gemini 和 Codex 都从这些片段构造请求，三种模型看到的内容一致。纯音频任务的提示词（audio change）合并后也会自动沿用。

### D3 结构化输出的 JSON Schema
- 新增 `analysis/schema_util.py`，提供 `strict_json_schema(model)`：
  - 基于 `model_json_schema()`，递归处理每个 object：设置 `additionalProperties: false`，把全部属性列入 `required`。
  - 删除 `default` 与 `title`（只删关键字，不删同名属性，例如 `KeyPoint.title`）。
  - `$ref` 只保留自身，删除同级关键字。实测 Codex 严格模式会拒绝 `$ref` 带 `description` 的写法。
  - 可空字段保留 `anyOf [..., {"type":"null"}]`。
- Codex（`--output-schema`）要求严格 schema。Gemini（`response_json_schema`）也接受这种写法，所以两者共用。
- 解析仍用 `VideoAnalysis.model_validate_json`，后处理沿用 `_postprocess`。后处理从 `analyzer.py` 移到 `analysis/postprocess.py`，三个分析器共用。

### D4 Gemini 适配器（`analysis/gemini.py`）
- `GeminiAnalyzer(settings, client_factory=None)`。默认工厂是 `genai.Client()`，设置 `http_options=HttpOptions(timeout=600_000)`（单位毫秒）。
- **请求**：
  - `contents`：`TextPart` 转成文字；`ImagePart` 读取文件后用 `Part.from_bytes` 传入。
  - `config`：`system_instruction`，`response_mime_type="application/json"`，`response_json_schema=strict_json_schema(VideoAnalysis)`，`max_output_tokens=32768`。
- **响应判定顺序**：
  1. `prompt_feedback.block_reason` 有值 → 拒答。
  2. 没有 candidate → 结果不完整。
  3. `finish_reason == MAX_TOKENS` → 结果不完整。
  4. `finish_reason` 属于安全类（`SAFETY`、`PROHIBITED_CONTENT`、`BLOCKLIST`、`SPII`、`RECITATION`、`IMAGE_SAFETY`、`IMAGE_PROHIBITED_CONTENT`）→ 拒答。
  5. 其余情况取 `response.text` 解析。
- **大小**：截图最多 20 张，缩放后每张约 100–300 KB，总量在 20 MB 的内联上限以内。不使用 Files API。
- **测试替身**：注入假的 client，它的 `models.generate_content` 返回构造好的 `types.GenerateContentResponse`，或者抛出 `errors.ClientError(code, response_json)`。测试不联网。

### D5 Codex 适配器（`analysis/codex.py`）
- **命令**：`CodexAnalyzer(settings, runner=None)` 构造如下命令：
  ```
  <codex> exec --json --ephemeral --skip-git-repo-check --ignore-user-config --ignore-rules
          -s read-only -C <临时空目录> --output-schema <临时目录/schema.json>
          -o <临时目录/out.json> -c model_reasoning_effort="<effort>" [-m <model>]
          --image=<F01.jpg> --image=<F02.jpg> ...
  ```
  - 图片用 `--image=<路径>` 的写法逐个传入，避免多值参数吞掉后面的参数。
  - 提示词从标准输入传入：系统提示 + 正文。正文在每个截图标注处写「（附图 n）」，并写明「截图按顺序作为附图提供」。
- **安全**：转写和截图来自不可信的视频，可能含提示词注入。
  - `-s read-only`：不能写文件，沙箱默认断网。
  - `codex exec` 非交互，会立即拒绝所有提权请求。
  - 附图写在临时目录中工作目录以外的位置，由 CLI 读取。工作目录保持为空。
  - `--ignore-user-config`：不加载用户的 MCP 服务器与配置。
  - `--ephemeral`：不保存会话。
  - `-C` 指向空的临时目录。
  - 提示词要求「不要运行命令、不要读取文件，只依据本消息内容回答」。
  - 输出只写入本地 `analysis.json`，并按 schema 校验。
- **可执行文件**：查找顺序为 `settings.codex_bin` → `shutil.which("codex")`。子进程环境在 PATH 前面加上 codex 所在目录，确保 `#!/usr/bin/env node` 能找到 node。
- **结果判定**（`runner` 返回退出码、标准输出、标准错误）：
  1. 找不到可执行文件，或标准错误含 `Not logged in` → `LLM_NOT_CONFIGURED`。
  2. 超过 `codex_timeout_s` 时结束进程 → `LLM_ERROR`（超时）。
  3. 退出码非 0：取标准输出里最后一条 `turn.failed` 或 `error` 事件的 message，没有就取标准错误最后一行。如果 message 本身是 API 错误 JSON，取其中的 `error.message`。截断到 300 字 → `LLM_ERROR`。
  4. 退出码为 0：读取 `out.json` 并解析；文件缺失或不符合结构 → `ANALYSIS_INCOMPLETE`。
- **日志**：服务日志记录退出码与原因，不记录提示词全文。
- **测试替身**：注入 `runner(args, stdin, env, timeout) -> CompletedRun`，测试检查参数并模拟各种输出。另有一个默认不运行的 `network` 标记测试，跑真实 `codex`。

### D6 按任务选择分析器
- `Pipeline` 新增可选参数 `analyzers: Mapping[LlmProvider, Analyzer] | None`。
  - 分析阶段使用 `analyzers[job.llm_provider or settings.llm_provider]`。
  - 映射为空或缺少该模型时，退回原来的 `analyzer` 参数。现有测试的构造方式不用改。
- 分析开始时，阶段消息改为「正在用 Codex 分析…」（显示名随模型变化）。
- `wiring.py` 构造三个分析器。

### D7 API
- **`POST /api/jobs`**：请求体新增可选字段 `provider`。
- **`POST /api/uploads`**：新增可选查询参数 `?provider=`。
- **`POST /api/jobs/{id}/retry`**：新增可选 JSON 请求体 `{"provider": ...}`；不带请求体时沿用任务原来的模型。
- **创建和重试时**：未指定 `provider` 就写入配置默认值，任务创建后 `llm_provider` 总有值。
- **`GET /api/health`** 新增：
  - `llm_provider`：默认模型。
  - `llm_providers`：`[{id, name, configured, model}]`。
  - `llm_configured` 改为表示「默认模型是否可用」。只用 Claude 时，含义与原来相同。
- **配置检测**（只读本机状态，不发请求）：
  - Claude：沿用现有检测。
  - Gemini：存在 `GEMINI_API_KEY` 或 `GOOGLE_API_KEY`。
  - Codex：能找到 `codex`，且 `$CODEX_HOME/auth.json` 存在（`CODEX_HOME` 默认 `~/.codex`），或设置了 `CODEX_API_KEY`。
- 任务 JSON 自然带上 `llm_provider` 字段。

**错误码表（新增情况，均沿用现有错误码）：**

| 情况 | 错误码 | HTTP / 任务状态 | 说明要点 |
| --- | --- | --- | --- |
| `provider` 取值不在三者之内 | `INVALID_INPUT` | 400 | 「分析模型只能是 codex、gemini、claude 之一」 |
| 重试时指定 `provider`，但任务不是 failed 或 cancelled | `INVALID_STATE` | 409 | 现有行为 |
| Gemini 没有 key | `LLM_NOT_CONFIGURED` | 任务失败 | 到 Google AI Studio 创建免费 key，写进 env 文件中的 `GEMINI_API_KEY`，重启服务 |
| Gemini key 无效（400 且原因含 API key；或 401、403） | `LLM_NOT_CONFIGURED` | 任务失败 | key 无效或没有权限，换一个 key |
| Gemini 429 | `LLM_ERROR` | 任务失败 | 免费额度或频率上限已用完，稍后重试或换模型 |
| Gemini 5xx | `LLM_ERROR` | 任务失败 | 服务繁忙，稍后重试 |
| Gemini 其他错误 | `LLM_ERROR` | 任务失败 | 状态码与原因 |
| Gemini 网络错误或超时 | `LLM_ERROR` | 任务失败 | 网络连接失败或超时 |
| Gemini 被拦截或安全终止 | `ANALYSIS_REFUSED` | 任务失败 | 「Gemini 拒绝分析此内容」 |
| 找不到 `codex` | `LLM_NOT_CONFIGURED` | 任务失败 | 安装 Codex CLI，或设置 `VIDLENS_CODEX_BIN` |
| Codex 未登录 | `LLM_NOT_CONFIGURED` | 任务失败 | 在终端执行 `codex login` |
| Codex 超时 | `LLM_ERROR` | 任务失败 | 超过 N 秒未完成，可重试或换模型 |
| Codex 其他失败 | `LLM_ERROR` | 任务失败 | Codex 返回的原因，例如额度用完、模型不可用 |
| 输出缺失或不符合结构（两个模型都适用） | `ANALYSIS_INCOMPLETE` | 任务失败 | 现有说明 |

**向后兼容：**
- 不传新参数时，接口行为与原来相同；唯一的区别是默认模型从 Claude 变为 Codex（由配置决定，可以改回）。
- 老任务的 `llm_provider` 为 `None`，可以正常读取、重试。
- 前端兼容缺少 `llm_providers` 的健康检查响应（不显示下拉框选项时按默认模型处理）。

### D8 网页
- 链接输入框下方、「开始分析」按钮左侧，新增「分析模型」下拉框：
  - 选项来自健康检查；未配置的选项显示「（未配置）」，仍然可以选择。
  - 默认选中配置值。
  - 选择保存到 `localStorage`，刷新页面后保留。
- 链接提交和文件上传都带上当前选中的模型。
- 任务详情的元信息行显示「分析模型：Codex」。
- 失败或取消的任务，在「重试」按钮旁显示一个同样的下拉框，默认选中任务原来的模型。
- 健康提示按默认模型给出配置办法：
  - Codex：执行 `codex login`。
  - Gemini：设置 `GEMINI_API_KEY`。
  - Claude：沿用原文。
- 全部用 `textContent` / `createElement` 渲染。

### D9 常驻服务与凭据
- Gemini key 由用户写进 `~/Library/Application Support/vidlens/env`（`GEMINI_API_KEY=...`，权限 600，安装脚本不覆盖），然后执行 `install-service.sh restart`。README 写明步骤。
- Codex 使用用户的 `~/.codex` 登录信息。launchd 的 PATH 已包含 node 所在目录，nvm 安装的 codex 也在其中；如果找不到，可以在 env 文件中设置 `VIDLENS_CODEX_BIN`。
- 安装脚本不改动。

### D10 隐私说明
- README「分析模型」一节写明：
  - Gemini 免费档的内容会被 Google 用于改进产品。
  - Codex 走 ChatGPT 账号，是否用于训练取决于 ChatGPT「数据控制」中的设置。
  - Claude 按 Anthropic API 条款处理。

## Risks / Trade-offs

- **Codex 输出格式变化**：`codex exec` 的 JSONL 事件格式和错误文案可能随版本变化。错误分类只依赖两点：退出码，以及 `Not logged in` 这一处文案。其余原因原样附在说明里。认不出的失败仍是 `LLM_ERROR`，不会误报成功。
- **Codex 额度与速度**：取决于用户的 ChatGPT 套餐。一次分析可能需要数分钟，超时默认 900 秒。
- **Gemini 免费档的模型与额度会调整**：模型名可以通过配置修改。遇到 429 时，提示「稍后重试或换模型」。
- **质量差异**：Gemini 和 Codex 的中文长文与看图质量需要实测。验收时，用同一个任务分别跑两个模型，对比结果。
- **提示词注入**：见 D5 的最小权限设置。Gemini 只是 API 调用，没有工具权限。
