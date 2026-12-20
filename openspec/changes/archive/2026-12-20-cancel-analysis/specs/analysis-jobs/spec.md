## MODIFIED Requirements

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
