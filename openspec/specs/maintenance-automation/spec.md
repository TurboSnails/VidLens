# maintenance-automation Specification

## Purpose

持续验证 VidLens 依赖的外部视频平台与 yt-dlp 仍然可用：定时用真实视频跑通下载链路，失败时主动告警，并在 yt-dlp 发布新版时自动提出升级。

## Requirements

### Requirement: 定时真实平台巡检
系统 SHALL 每周至少一次在 Linux 与 macOS 上，用真实 YouTube、X、抖音与 B 站公开视频执行解析、下载、转写（字幕与语音识别各一次）和抽帧，并支持手动触发；依赖锁文件、视频获取或媒体处理代码变更的 PR 也 SHALL 运行同一巡检。

#### Scenario: 平台链路正常
- **WHEN** 定时巡检运行且 YouTube、X、抖音、B 站样例均能下载并截出关键帧（YouTube 另完成字幕与语音识别）
- **THEN** 巡检通过

#### Scenario: 单个 X 样例失效
- **WHEN** 第一条 X 样例推文已删除，第二条可用
- **THEN** 巡检仍通过，不产生误报

#### Scenario: YouTube 人机验证
- **WHEN** YouTube 返回人机验证，间隔重试 3 次后仍然如此
- **THEN** 该用例记为跳过（结果不确定）并写明原因，不判定为平台失效

#### Scenario: 抖音分享页失效
- **WHEN** 抖音样例解析或下载失败（含分享页改版）
- **THEN** 巡检失败并按「巡检失败告警」处理

#### Scenario: B 站多 P 样例
- **WHEN** 巡检处理 B 站多 P 样例的第 2 P
- **THEN** 解析得到第 2 P 的标题与时长，下载并截出关键帧；失败时巡检失败并按「巡检失败告警」处理

#### Scenario: B 站限流
- **WHEN** B 站对巡检机器返回限流（HTTP 412 等），间隔重试 3 次后仍然如此
- **THEN** 该用例记为跳过（结果不确定）并写明原因，不判定为平台失效（GitHub 托管机器的数据中心 IP 常见）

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

### Requirement: 本机定时巡检
系统 SHALL 提供在用户 Mac 上安装每周定时巡检的脚本：每次在独立的 main 克隆中更新到最新 origin/main 后运行同一套巡检，YouTube 人机验证与 B 站限流在重试后仍失败时 SHALL 判为失败（不跳过）；失败时 SHALL 发系统通知，并在 GitHub 开独立于 CI 巡检的 issue（已存在则追加评论），之后通过时 SHALL 评论并关闭该 issue。巡检 SHALL NOT 修改用户的工作目录或当前分支。

#### Scenario: 本机巡检通过
- **WHEN** 定时任务触发且 YouTube、X 样例均成功
- **THEN** 不发通知，已有的本机巡检失败 issue 被评论并关闭

#### Scenario: 本机 YouTube 人机验证
- **WHEN** 本机巡检中 YouTube 重试 3 次后仍为人机验证
- **THEN** 巡检判为失败，发系统通知并开（或追加）本机巡检失败 issue

#### Scenario: 本机 B 站限流
- **WHEN** 本机巡检中 B 站重试 3 次后仍被限流
- **THEN** 巡检判为失败，发系统通知并开（或追加）本机巡检失败 issue

#### Scenario: 无法更新巡检克隆
- **WHEN** 拉取 origin/main 失败（如断网）
- **THEN** 本次不运行测试，记录错误日志并发系统通知

#### Scenario: 不影响用户工作区
- **WHEN** 用户的仓库工作目录处于其他分支或有未提交改动
- **THEN** 巡检只使用自己的克隆，用户工作目录不变

### Requirement: yt-dlp 自动升级 PR
系统 SHALL 每天检查 yt-dlp 新版本，有新版时自动开升级 PR，该 PR SHALL 触发常规 CI 与真实平台巡检；系统不自动合并。

#### Scenario: yt-dlp 发布新版
- **WHEN** PyPI 上出现比锁文件更新的 yt-dlp 版本
- **THEN** 出现一个只升级 yt-dlp 的 PR，并在其上运行 ci 与 canary 检查

#### Scenario: 其他依赖
- **WHEN** yt-dlp 以外的 Python 依赖有新版本
- **THEN** 不自动开升级 PR

### Requirement: 巡检不重复请求样例
同一轮巡检中，系统 SHALL 只对 YouTube 样例执行一次解析与下载，字幕、语音识别与抽帧的检查共用这份文件，以减少触发平台反爬的机会。

#### Scenario: 字幕与语音识别共用下载
- **WHEN** 一轮巡检依次检查 YouTube 样例的字幕和语音识别
- **THEN** YouTube 样例只被解析、下载一次，两项检查使用同一份文件

#### Scenario: 人机验证时不重复尝试
- **WHEN** YouTube 样例重试 3 次后仍为人机验证
- **THEN** 依赖该样例的检查都得到同样的结果（跳过，或在本机巡检中判为失败），不再发起新的请求
