## MODIFIED Requirements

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
