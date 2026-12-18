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
系统 SHALL 允许取消 `queued` 或 `running` 的任务；对已结束的任务取消返回冲突错误 `INVALID_STATE`。

#### Scenario: 取消排队中的任务
- **WHEN** 用户取消一个 `queued` 任务
- **THEN** 任务立即变为 `cancelled` 且不会被执行

### Requirement: 重试任务
系统 SHALL 允许重试 `failed` 或 `cancelled` 的任务：任务回到 `queued`，清除错误信息，保留已下载的视频以便复用；对其他状态重试返回 `INVALID_STATE`。

#### Scenario: 重试失败任务
- **WHEN** 用户重试一个 `failed` 任务
- **THEN** 任务变为 `queued` 并重新执行

### Requirement: 本机 API
系统 SHALL 只监听 127.0.0.1，提供 JSON API：创建任务、列出任务（按创建时间倒序）、查询任务、取消、重试、获取文档（Markdown 与安全渲染后的 HTML）、下载 zip、获取任务目录内的截图文件、健康检查（ffmpeg 是否可用、模型凭据是否已配置）。错误响应统一为 `{"error": {"code", "message"}}`。

#### Scenario: 创建任务
- **WHEN** 客户端以合法 YouTube 链接调用创建接口
- **THEN** 返回 201 和任务信息，状态为 `queued`

#### Scenario: 获取文件防目录穿越
- **WHEN** 客户端请求任务文件 `../../etc/passwd`
- **THEN** 返回 404，不读取任务目录外的文件

#### Scenario: 未完成任务获取文档
- **WHEN** 客户端获取一个未完成任务的文档
- **THEN** 返回 409，错误码 `INVALID_STATE`

### Requirement: 网页界面
系统 SHALL 在根路径提供网页：输入框可粘贴链接或分享文案并提交；显示环境健康提示（缺 ffmpeg 或模型凭据时醒目提示）；显示最近任务列表；任务详情显示阶段、进度条、错误原因，提供取消、重试按钮；完成后显示文档预览与「下载 Markdown」按钮。页面在任务未结束时自动刷新进度。

#### Scenario: 提交并查看进度
- **WHEN** 用户粘贴链接点击「开始分析」
- **THEN** 页面出现该任务，进度条随处理推进更新，完成后显示文档预览

#### Scenario: 提交被拒
- **WHEN** 用户提交抖音链接
- **THEN** 页面在输入框下方显示「暂不支持抖音」之类的中文提示，不创建任务
