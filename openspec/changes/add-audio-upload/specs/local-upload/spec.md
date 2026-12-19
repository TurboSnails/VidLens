## MODIFIED Requirements

### Requirement: 上传校验
系统 SHALL 只接受扩展名为 mp4、mov、m4v、mkv、webm、avi（视频）或 mp3、m4a、wav、aac、flac、ogg、opus（音频）的文件，并按 ffprobe 读出的内容决定类型：含真实视频流（不计 `attached_pic` 封面图）时为视频，否则含音频流时为音频，两者都没有时拒绝。文件大小不得超过配置上限（默认 2 GB，`VIDLENS_MAX_UPLOAD_MB`）；视频时长不得超过链接任务的时长上限（`VIDLENS_MAX_DURATION`，默认 30 分钟），音频时长不得超过音频时长上限（`VIDLENS_MAX_AUDIO_DURATION`，默认 2 小时）。任一不满足时 SHALL 拒绝并返回中文原因，不创建任务，并删除已接收的数据。

#### Scenario: 扩展名不支持
- **WHEN** 用户上传 `会议纪要.docx`
- **THEN** 返回 400，错误码 `UNSUPPORTED_FILE`，提示支持的格式（含视频与音频格式），不创建任务

#### Scenario: 伪装成视频的文件
- **WHEN** 用户上传扩展名为 `.mp4` 但内容是文本的文件
- **THEN** 返回 400，错误码 `UNSUPPORTED_FILE`，提示无法识别为视频或音频，已接收的数据被删除

#### Scenario: 伪装成音频的文件
- **WHEN** 用户上传扩展名为 `.mp3` 但内容是文本的文件
- **THEN** 返回 400，错误码 `UNSUPPORTED_FILE`，提示无法识别为视频或音频，已接收的数据被删除，不创建任务

#### Scenario: 超过大小上限
- **WHEN** 用户上传 3 GB 的文件（上限 2 GB）
- **THEN** 服务端在声明大小超限时立即拒绝；未声明大小时在累计接收超过上限时中止接收；返回 413，错误码 `FILE_TOO_LARGE`，不创建任务

#### Scenario: 超过时长上限
- **WHEN** 用户上传 45 分钟的视频（上限 30 分钟）
- **THEN** 返回 400，错误码 `VIDEO_TOO_LONG`，不创建任务

#### Scenario: 音频超过时长上限
- **WHEN** 用户上传 2 小时 30 分钟的音频（音频上限 2 小时）
- **THEN** 返回 400，错误码 `VIDEO_TOO_LONG`，说明为「音频时长（2:30:00）超过上限（2:00:00）」，不创建任务

#### Scenario: 长音频不受视频上限限制
- **WHEN** 用户上传 90 分钟的音频（视频上限 30 分钟、音频上限 2 小时）
- **THEN** 返回 201 并创建音频任务

#### Scenario: 磁盘空间不足
- **WHEN** 声明的文件大小超过数据目录所在磁盘的可用空间
- **THEN** 返回 507，错误码 `INSUFFICIENT_STORAGE`，不开始写入

## ADDED Requirements

### Requirement: 上传音频文件创建任务
系统 SHALL 为校验为音频的上传文件创建来源为「本地文件」的任务，并在视频信息中标记为纯音频（`audio_only=true`）；标题为文件名去扩展名，时长为 ffprobe 读出的时长。音频任务的转写、分析、文档阶段与视频任务一致，截图阶段按「音频任务跳过截图」处理；完成后的清理、失败后的重试与视频上传一致。

#### Scenario: 上传 mp3 成功
- **WHEN** 用户上传一个 50 分钟的 `播客第 12 期.mp3`
- **THEN** 返回 201，任务平台为本地文件、标题为「播客第 12 期」、标记为纯音频，随后按正常流程推进

#### Scenario: 带封面的音频
- **WHEN** 用户上传内嵌专辑封面（`attached_pic` 视频流）的 mp3
- **THEN** 系统按音频处理，不对封面截图

#### Scenario: 只有音轨的视频容器
- **WHEN** 用户上传扩展名为 `.mp4` 但只含音频流的文件
- **THEN** 系统按音频处理，适用音频时长上限

#### Scenario: 视频文件不受影响
- **WHEN** 用户上传含真实视频流的 `.mp4`
- **THEN** 系统按视频处理，`audio_only` 为假，行为与此前一致
