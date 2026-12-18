## Purpose

持续验证 VidLens 依赖的外部视频平台与 yt-dlp 仍然可用：定时用真实视频跑通下载链路，失败时主动告警，并在 yt-dlp 发布新版时自动提出升级。

## ADDED Requirements

### Requirement: 定时真实平台巡检
系统 SHALL 每周至少一次在 Linux 与 macOS 上，用真实 YouTube 与 X 公开视频执行解析、下载、转写（字幕与语音识别各一次）和抽帧，并支持手动触发；依赖锁文件、视频获取或媒体处理代码变更的 PR 也 SHALL 运行同一巡检。

#### Scenario: 平台链路正常
- **WHEN** 定时巡检运行且 YouTube、X 样例均能下载、转写并截出关键帧
- **THEN** 巡检通过

#### Scenario: 单个 X 样例失效
- **WHEN** 第一条 X 样例推文已删除，第二条可用
- **THEN** 巡检仍通过，不产生误报

#### Scenario: YouTube 人机验证
- **WHEN** YouTube 返回人机验证，间隔重试 3 次后仍然如此
- **THEN** 该用例记为跳过（结果不确定）并写明原因，不判定为平台失效

#### Scenario: 样例链接只读取固定的公开视频
- **WHEN** 巡检运行
- **THEN** 只访问测试中写死的公开视频链接，不使用任何账号凭据或 cookies

### Requirement: 巡检失败告警
定时或手动巡检失败时，系统 SHALL 在仓库中开一个巡检失败 issue（已存在未关闭的则追加评论），附运行链接；之后巡检通过时 SHALL 评论并关闭该 issue。PR 上的巡检结果只体现在 PR 检查中，不开 issue。

#### Scenario: 首次失败
- **WHEN** 定时巡检失败且没有未关闭的巡检失败 issue
- **THEN** 新建一个 issue，包含运行链接与常见原因

#### Scenario: 连续失败
- **WHEN** 已有未关闭的巡检失败 issue，巡检再次失败
- **THEN** 在该 issue 下追加评论，不新建 issue

#### Scenario: 恢复
- **WHEN** 已有未关闭的巡检失败 issue，巡检通过
- **THEN** 评论“已恢复”并关闭该 issue

### Requirement: yt-dlp 自动升级 PR
系统 SHALL 每天检查 yt-dlp 新版本，有新版时自动开升级 PR，该 PR SHALL 触发常规 CI 与真实平台巡检；系统不自动合并。

#### Scenario: yt-dlp 发布新版
- **WHEN** PyPI 上出现比锁文件更新的 yt-dlp 版本
- **THEN** 出现一个只升级 yt-dlp 的 PR，并在其上运行 ci 与 canary 检查

#### Scenario: 其他依赖
- **WHEN** yt-dlp 以外的 Python 依赖有新版本
- **THEN** 不自动开升级 PR
