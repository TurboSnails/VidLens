## ADDED Requirements

### Requirement: 截图失败的原因
ffmpeg 失败时，系统 SHALL 在说明中给出 ffmpeg 报告的错误原因，并整理为一行；SHALL NOT 包含 ffmpeg 版本信息、视频元数据（如标题）与该任务文件所在的目录路径。所有截图都失败时，任务的错误说明 SHALL 附上原因。

#### Scenario: 视频文件损坏
- **WHEN** 场景检测或截图时 ffmpeg 因文件损坏退出
- **THEN** 说明中有 ffmpeg 报告的原因（如 `moov atom not found`），没有版本信息与目录路径

#### Scenario: 视频带标题（安全）
- **WHEN** 视频文件的元数据带标题，且 ffmpeg 处理失败
- **THEN** 说明与日志中不出现该标题

#### Scenario: 全部截图失败
- **WHEN** 所有候选时间点都截图失败
- **THEN** 任务失败，错误码 `FRAMES_FAILED`，说明中包含失败原因
