# video-acquisition Specification

## Purpose

把受支持平台的视频和可用的人工字幕获取到本机，供转写与抽帧使用，并让用户看到进度、能取消和重试，处理完不长期保留原视频。

## Requirements

### Requirement: 时长上限
系统 SHALL 在下载前检查视频时长；超过配置上限（默认 1800 秒）时任务失败，错误码 `VIDEO_TOO_LONG`，说明中给出实际时长与上限。时长未知时允许继续。

#### Scenario: 超出时长上限
- **WHEN** 视频时长为 3600 秒且上限为 1800 秒
- **THEN** 任务失败，错误码 `VIDEO_TOO_LONG`，且不下载视频

### Requirement: 下载视频与字幕
系统 SHALL 下载一份含音轨的视频文件（分辨率不高于 720p 即可满足截图需求），并在平台提供人工字幕时一并下载中文或英文字幕。

#### Scenario: 带人工字幕的视频
- **WHEN** 视频提供英文人工字幕
- **THEN** 系统下载视频文件和该字幕文件，供转写步骤优先使用

### Requirement: 下载进度
系统 SHALL 在下载过程中持续更新任务进度（0–100 的整数百分比和阶段说明），网页可见。

#### Scenario: 进度更新
- **WHEN** 下载进行中
- **THEN** 查询任务时进度随下载推进单调不减

### Requirement: 取消下载
系统 SHALL 在用户取消后尽快（不晚于下一次进度回调或当前步骤结束）停止处理，任务状态变为 `cancelled`，并清理不完整的下载文件。

#### Scenario: 下载中取消
- **WHEN** 用户在下载阶段取消任务
- **THEN** 任务状态变为 `cancelled`，后续步骤不再执行

### Requirement: 原视频清理
系统 SHALL 在任务成功完成后默认删除下载的原视频文件，只保留截图、转写与文档；配置 `VIDLENS_KEEP_VIDEO=1` 时保留。任务失败或取消时保留已下载文件以便重试复用。

#### Scenario: 完成后删除原视频
- **WHEN** 任务成功完成且未配置保留
- **THEN** 任务目录中不再有视频文件，文档和截图仍在

#### Scenario: 重试复用已下载视频
- **WHEN** 任务在分析阶段失败后被重试，且视频文件仍在
- **THEN** 系统跳过下载，直接从转写/抽帧继续

### Requirement: 抖音视频获取
系统 SHALL 通过抖音手机分享页获取抖音作品的元数据与视频，不使用登录状态或浏览器 cookies：短链先跟随跳转得到作品编号，再读取 `www.iesdouyin.com/share/video/<id>/` 页面内嵌的数据，取得标题、作者、时长、发布时间、封面与视频地址，并通过与其他平台相同的下载流程（进度、取消、清理、时长上限）下载视频。抖音没有平台字幕，转写一律走语音识别。

#### Scenario: 短链作品下载成功
- **WHEN** 用户提交的抖音短链跳转到一个公开视频作品
- **THEN** 解析得到标题、作者、时长（秒），原链接为 `https://www.douyin.com/video/<id>`，视频下载为 mp4 并进入语音识别

#### Scenario: 作品不可见
- **WHEN** 分享页数据表明作品已删除、仅自己可见或审核中
- **THEN** 任务失败，错误码 `VIDEO_UNAVAILABLE`，提示包含抖音页面给出的原因

#### Scenario: 图文作品
- **WHEN** 作品是图文（没有视频）
- **THEN** 任务失败，错误码 `NO_VIDEO`，提示「该抖音作品是图文，暂只支持视频作品」

#### Scenario: 分享页结构变化
- **WHEN** 分享页中找不到内嵌数据或缺少视频地址
- **THEN** 任务失败，错误码 `DOWNLOAD_FAILED`，提示抖音页面可能已改版

#### Scenario: 短链跳转到非抖音地址
- **WHEN** `v.douyin.com` 短链跳转后的地址不是抖音作品页（主机不属于 douyin.com / iesdouyin.com，或路径中没有作品编号）
- **THEN** 任务失败，错误码 `UNSUPPORTED_URL`，不读取跳转后页面的内容，也不进入解析与下载

#### Scenario: 视频地址不属于抖音
- **WHEN** 分享页给出的视频地址不是 https，或主机不属于抖音的视频域名
- **THEN** 任务失败，错误码 `DOWNLOAD_FAILED`，不访问该地址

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
