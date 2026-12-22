# analysis-jobs Specification

## Purpose

管理一次「链接到文档」的处理任务的完整生命周期，并通过只监听本机的 API 与网页界面让用户提交链接、查看进度、取消、重试和查看结果。

## Requirements

### Requirement: 任务生命周期
任务 SHALL 具有状态：`queued`、`running`、`done`、`failed`、`cancelled`；运行中记录当前阶段（`resolving`、`downloading`、`transcribing`、`extracting_frames`、`analyzing`、`rendering`）、0–100 进度、各阶段开始与结束时间；失败时记录错误码与说明。任务信息持久化在本地数据目录，服务重启后仍可查看。

#### Scenario: 成功完成
- **WHEN** 任务各阶段均成功
- **THEN** 状态为 `done`，进度为 100，可以获取文档

#### Scenario: 服务重启
- **WHEN** 服务在任务 `running` 时退出并重新启动
- **THEN** 该任务被标记为 `failed`，错误码 `INTERRUPTED`，可以重试

### Requirement: 串行执行
系统 SHALL 同一时间只运行一个任务，其余任务按提交顺序排队。

#### Scenario: 重复提交
- **WHEN** 用户连续提交同一个链接两次
- **THEN** 系统创建两个独立任务，第二个在第一个结束后开始

### Requirement: 取消任务
系统 SHALL 允许取消 `queued` 或 `running` 的任务；对已结束的任务取消返回冲突错误 `INVALID_STATE`。任务处于任何阶段（含 `analyzing`）时取消，系统 SHALL 在约 1 秒内把任务结束为 `cancelled`，不等待模型调用返回；被放弃的模型调用 SHALL 不写入任务目录，其结果被丢弃。服务停止时正在分析的任务 SHALL 同样立即中断，结束为可重试的失败（`INTERRUPTED`）。

#### Scenario: 取消排队中的任务
- **WHEN** 用户取消一个 `queued` 任务
- **THEN** 任务立即变为 `cancelled` 且不会被执行

#### Scenario: 取消分析中的任务
- **WHEN** 任务处于 `analyzing`，模型调用尚未返回，用户点击「取消」
- **THEN** 约 1 秒内任务变为 `cancelled`，`analyzing` 阶段记录结束时间，任务目录中没有 `analysis.json` 与 `report.md`；队列中的下一个任务随即开始

#### Scenario: 被放弃的调用稍后返回
- **WHEN** 分析中的任务已被取消，被放弃的 Claude 或 Gemini 调用随后返回了结果或错误
- **THEN** 结果被丢弃，任务保持 `cancelled`，错误信息不写入任务

#### Scenario: 服务停止时正在分析
- **WHEN** 服务停止时有任务处于 `analyzing`
- **THEN** 任务立即结束为 `failed`，错误码 `INTERRUPTED`，可重试

#### Scenario: 取消后重试
- **WHEN** 用户重试一个在分析中被取消的任务
- **THEN** 任务复用已下载的媒体、转写与截图，直接重新进入分析阶段

### Requirement: 重试任务
系统 SHALL 允许重试 `failed` 或 `cancelled` 的任务：任务回到 `queued`，清除错误信息，保留已下载的视频以便复用；对其他状态重试返回 `INVALID_STATE`。

#### Scenario: 重试失败任务
- **WHEN** 用户重试一个 `failed` 任务
- **THEN** 任务变为 `queued` 并重新执行

### Requirement: 本机 API
系统 SHALL 只监听 127.0.0.1，提供 JSON API：创建任务、上传视频文件创建任务、列出任务（按创建时间倒序）、查询任务、取消、重试、获取文档（Markdown 与安全渲染后的 HTML）、下载 zip、获取任务目录内的截图文件、健康检查（ffmpeg 是否可用、模型凭据是否已配置）。错误响应统一为 `{"error": {"code", "message"}}`。写操作（含上传）SHALL 拒绝非本机来源的跨站请求。

#### Scenario: 创建任务
- **WHEN** 客户端以合法 YouTube 链接调用创建接口
- **THEN** 返回 201 和任务信息，状态为 `queued`

#### Scenario: 上传创建任务
- **WHEN** 客户端以原始字节流上传一个合法 mp4，并在请求中给出原始文件名
- **THEN** 返回 201 和任务信息，平台为 `local`，状态为 `queued`

#### Scenario: 跨站上传被拒
- **WHEN** 其他网站的页面向上传接口发起请求（Origin 不是本机）
- **THEN** 返回 403，错误码 `FORBIDDEN`，不接收数据

#### Scenario: 获取文件防目录穿越
- **WHEN** 客户端请求任务文件 `../../etc/passwd`
- **THEN** 返回 404，不读取任务目录外的文件

#### Scenario: 未完成任务获取文档
- **WHEN** 客户端获取一个未完成任务的文档
- **THEN** 返回 409，错误码 `INVALID_STATE`

### Requirement: 网页界面
系统 SHALL 在根路径提供网页：输入框可粘贴链接或分享文案并提交；也可拖放或选择一个本地视频文件上传，上传中显示进度并可取消；显示环境健康提示（缺 ffmpeg 或模型凭据时醒目提示）；显示最近任务列表；任务详情显示阶段、进度条、错误原因，提供取消、重试按钮；完成后显示文档预览与「下载 Markdown」按钮。页面在任务未结束时自动刷新进度。

#### Scenario: 提交并查看进度
- **WHEN** 用户粘贴链接点击「开始分析」
- **THEN** 页面出现该任务，进度条随处理推进更新，完成后显示文档预览

#### Scenario: 提交被拒
- **WHEN** 用户提交抖音链接
- **THEN** 页面在输入框下方显示「暂不支持抖音」之类的中文提示，不创建任务

#### Scenario: 拖放上传
- **WHEN** 用户把一个 mp4 文件拖到上传区域
- **THEN** 页面显示上传进度，上传完成后任务出现在列表中并开始处理

#### Scenario: 上传被拒
- **WHEN** 用户选择一个 mp3 文件
- **THEN** 页面在上传区域显示服务端返回的中文原因，不创建任务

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

### Requirement: 取消与重试的失败提示
用户在任务详情中点击「取消」或「重试」后，请求失败时，网页 SHALL 在任务详情中显示服务端返回的中文原因；没有原因时显示通用说明。该提示 SHALL 在自动刷新后保留，直到用户再次操作或切换任务。请求进行中，对应按钮 SHALL 不可重复点击。

#### Scenario: 取消已结束的任务
- **WHEN** 用户点击「取消」时任务刚好已经完成，服务端返回 `INVALID_STATE`
- **THEN** 任务详情更新为最新状态，并显示服务端返回的原因

#### Scenario: 重试时服务不可用
- **WHEN** 用户点击「重试」时服务已停止
- **THEN** 任务详情显示「网络连接失败」，按钮恢复可用
