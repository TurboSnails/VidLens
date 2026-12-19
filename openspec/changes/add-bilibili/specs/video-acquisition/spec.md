## ADDED Requirements

### Requirement: B 站视频获取
系统 SHALL 使用 yt-dlp 内置的 B 站提取器获取 B 站普通投稿视频的元数据与视频，不使用登录状态或浏览器 cookies（用户自行配置 `VIDLENS_COOKIES_FROM_BROWSER` 时沿用现有逻辑）。`b23.tv` 短链 SHALL 在获取阶段先跟随跳转，只有跳转结果是 B 站单个视频页时才继续。多 P 视频 SHALL 只处理一个分 P：链接带 `p=N` 时为第 N P，否则为第 1 P。下载 SHALL 优先选择 H.264 编码、不高于 720p 的画面，并通过与其他平台相同的下载流程（进度、取消、清理、时长上限）。

#### Scenario: 短链视频下载成功
- **WHEN** 用户提交的 `b23.tv` 短链跳转到一个公开 B 站视频
- **THEN** 解析得到标题、UP 主、时长（秒）、发布日期，原链接为 `https://www.bilibili.com/video/<BV 号>`（跳转地址带 `p` 时保留），视频下载为 mp4 并进入转写

#### Scenario: 多 P 视频指定分 P
- **WHEN** 用户提交 `https://www.bilibili.com/video/BV1bK411W797?p=2`
- **THEN** 系统只解析和下载第 2 P，标题包含「p02」，时长为第 2 P 的时长

#### Scenario: 多 P 视频未指定分 P
- **WHEN** 用户提交不带 `p` 参数的多 P 视频链接
- **THEN** 系统只解析和下载第 1 P，不把整个合集当作一个任务

#### Scenario: 短链跳转到非视频页
- **WHEN** `b23.tv` 短链跳转后的地址不是 B 站单个视频页（如番剧、直播、空间，或主机不属于 bilibili.com）
- **THEN** 任务失败，错误码 `UNSUPPORTED_URL`，提示只支持单个视频，不读取跳转后页面的内容，也不进入解析与下载

#### Scenario: 短链无效
- **WHEN** `b23.tv` 短链没有发生跳转（短链不存在或已过期）
- **THEN** 任务失败，错误码 `VIDEO_UNAVAILABLE`，提示短链接无效或已过期

#### Scenario: 视频已删除或地区受限
- **WHEN** B 站表示视频「可能已删除或地区受限」
- **THEN** 任务失败，错误码 `VIDEO_UNAVAILABLE`，中文说明同时提到「已删除」与「地区受限」两种可能

#### Scenario: B 站限流
- **WHEN** B 站返回请求过于频繁（限流、HTTP 412）
- **THEN** 任务失败，错误码 `DOWNLOAD_FAILED`，中文说明提示请求太频繁、请稍后重试

#### Scenario: 需要登录
- **WHEN** B 站表示该视频仅登录用户可看
- **THEN** 任务失败，错误码 `LOGIN_REQUIRED`，说明中提示可设置 `VIDLENS_COOKIES_FROM_BROWSER`
