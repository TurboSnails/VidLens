## ADDED Requirements

### Requirement: 任务的分析模型
创建任务、上传文件创建任务、重试任务时，客户端 SHALL 可以指定分析模型（`codex`、`gemini`、`claude`）；未指定时，创建使用配置默认值，重试沿用任务原来的模型。任务信息 SHALL 包含 `llm_provider`。重试时更换模型 SHALL 复用已完成的下载、转写与截图。健康检查 SHALL 返回默认模型，以及每个模型是否已配置、使用哪个模型版本。

#### Scenario: 创建时指定模型
- **WHEN** 客户端以合法链接与 `provider: "gemini"` 调用创建接口
- **THEN** 返回 201，任务的 `llm_provider` 为 `gemini`

#### Scenario: 上传时指定模型
- **WHEN** 客户端上传合法 mp4，并带上查询参数 `provider=codex`
- **THEN** 返回 201，任务的 `llm_provider` 为 `codex`

#### Scenario: 模型取值非法（安全）
- **WHEN** 客户端在创建、上传或重试时传入 `provider: "../../bin/sh"`
- **THEN** 返回 400，错误码 `INVALID_INPUT`，不创建或修改任务，不执行任何命令

#### Scenario: 换模型重试
- **WHEN** 一个任务用 Claude 分析时失败，用户以 `provider: "codex"` 重试
- **THEN** 任务的 `llm_provider` 变为 `codex`；重新执行时不再下载、转写和截图，直接用 Codex 分析

#### Scenario: 重试不带请求体
- **WHEN** 客户端不带请求体重试一个 `llm_provider` 为 `gemini` 的失败任务
- **THEN** 任务仍用 Gemini 分析

#### Scenario: 健康检查列出模型
- **WHEN** 本机已登录 Codex、未设置 Gemini key
- **THEN** 健康检查返回 `llm_provider`；`llm_providers` 中 codex 的 `configured` 为真，gemini 为假

### Requirement: 网页选择分析模型
网页 SHALL 在「开始分析」按钮旁提供「分析模型」下拉框：选项来自健康检查，未配置的选项标注「（未配置）」，默认选中配置值，选择在刷新后保留。链接提交和文件上传都 SHALL 使用当前选中的模型。任务详情 SHALL 显示本次使用的分析模型。失败或已取消的任务，在「重试」按钮旁 SHALL 提供同样的下拉框，默认选中任务原来的模型。健康提示 SHALL 针对默认模型给出配置办法。

#### Scenario: 选择 Gemini 提交
- **WHEN** 用户在下拉框中选 Gemini，粘贴链接后点击「开始分析」
- **THEN** 创建的任务使用 Gemini，任务详情显示「分析模型：Gemini」

#### Scenario: 换模型重试
- **WHEN** 任务因 Claude 组织被停用而失败，用户在重试下拉框中选 Codex 后点击「重试」
- **THEN** 任务以 Codex 重新分析

#### Scenario: 默认模型未配置
- **WHEN** 默认模型为 Codex，但本机没有登录 Codex
- **THEN** 页面顶部提示执行 `codex login`
