# link-resolution Specification

## Purpose

把用户粘贴的链接或分享文案识别为某个受支持平台的视频，并在处理前解析出标题、作者、时长等元数据；无法处理时给出可读的失败原因。

## Requirements

### Requirement: 从输入文本中提取链接
系统 SHALL 接受纯链接或包含链接的分享文案，取其中第一个属于已知平台域名的 http(s) URL 作为处理对象；若没有已知平台的 URL，则取第一个 http(s) URL 用于判定错误类型。

#### Scenario: 分享文案中包含链接
- **WHEN** 用户提交「看看这个 App 演示 https://youtu.be/abc123XYZ00 太酷了」
- **THEN** 系统识别出 URL `https://youtu.be/abc123XYZ00`，平台为 YouTube

#### Scenario: 输入不含链接
- **WHEN** 用户提交空字符串或不含 http(s) URL 的文本
- **THEN** 系统拒绝提交，返回错误码 `INVALID_INPUT`，不创建任务

### Requirement: 平台识别与白名单
系统 SHALL 只处理受支持平台的链接。MVP 受支持平台为 YouTube（含 youtu.be、m.youtube.com、shorts 链接）与 X（x.com、twitter.com、mobile.twitter.com）。抖音、微信视频号、B 站、小红书为「已知但未支持」平台。其他域名一律视为不支持，且 MUST NOT 被交给下载器访问。

#### Scenario: 受支持平台
- **WHEN** 用户提交 `https://x.com/someone/status/1234567890`
- **THEN** 系统识别平台为 X 并创建任务

#### Scenario: 已知但未支持的平台
- **WHEN** 用户提交抖音、视频号、B 站或小红书链接
- **THEN** 系统拒绝提交，返回错误码 `PLATFORM_NOT_SUPPORTED_YET`，提示信息包含平台中文名

#### Scenario: 不支持的网站
- **WHEN** 用户提交 `https://example.com/video.mp4` 或 `http://127.0.0.1:8000/`
- **THEN** 系统拒绝提交，返回错误码 `UNSUPPORTED_URL`，且不对该地址发起任何网络请求

### Requirement: 解析视频元数据
系统 SHALL 在下载前解析视频的标题、作者、时长（秒）、封面地址、发布日期和规范化的原链接；缺失的字段记为空而不是失败。

#### Scenario: 元数据解析成功
- **WHEN** 任务开始处理一个公开 YouTube 视频
- **THEN** 任务的视频信息中包含标题、作者、时长和原链接

### Requirement: 解析失败给出原因
系统 SHALL 把平台侧失败归类为以下错误码之一并附中文说明：`LOGIN_REQUIRED`（需登录）、`PRIVATE_VIDEO`（私密）、`GEO_RESTRICTED`（地区限制）、`VIDEO_UNAVAILABLE`（链接失效或已删除）、`NO_VIDEO`（链接内没有视频）、`DOWNLOAD_FAILED`（其他原因，附原始信息摘要）。

#### Scenario: 私密视频
- **WHEN** 平台返回该视频为私密视频
- **THEN** 任务失败，错误码为 `PRIVATE_VIDEO`，说明为中文

#### Scenario: 无法归类的错误
- **WHEN** 平台返回无法识别的错误
- **THEN** 任务失败，错误码为 `DOWNLOAD_FAILED`，说明中包含原始错误的摘要（不超过 300 字符）
