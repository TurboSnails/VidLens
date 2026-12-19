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

#### Scenario: 样例链接只读取固定的公开视频
- **WHEN** 巡检运行
- **THEN** 只访问测试中写死的公开视频链接，不使用任何账号凭据或 cookies
