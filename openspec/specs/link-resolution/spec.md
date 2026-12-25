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
系统 SHALL 只处理受支持平台的链接。受支持平台为 YouTube（含 youtu.be、m.youtube.com、shorts 链接）、X（x.com、twitter.com、mobile.twitter.com）、抖音（v.douyin.com 短链、www.douyin.com/video/<id>、带 modal_id 参数的 douyin.com 链接、iesdouyin.com 分享页链接）、B 站（www.bilibili.com / bilibili.com / m.bilibili.com 的 `/video/BV…` 与 `/video/av…`、b23.tv 短链）与微信视频号（`weixin.qq.com/sph/<编号>` 分享链接，及其跳转到的 `channels.weixin.qq.com/finder-preview/pages/sph?id=<编号>`）。小红书为「已知但未支持」平台。抖音、B 站、视频号域名下不是单个视频的链接（如直播、用户主页、搜索页、番剧、课程、动态）SHALL 以 `UNSUPPORTED_URL` 拒绝。其他域名一律视为不支持，且 MUST NOT 被交给下载器访问。链接识别阶段 MUST NOT 发起网络请求（抖音、B 站短链在视频获取阶段展开）。

#### Scenario: 受支持平台
- **WHEN** 用户提交 `https://x.com/someone/status/1234567890`
- **THEN** 系统识别平台为 X 并创建任务

#### Scenario: 抖音分享文案
- **WHEN** 用户粘贴「7.43 复制打开抖音，看看【某某的作品】… https://v.douyin.com/AbCd123/ 01/01 abc:/」
- **THEN** 系统识别平台为抖音并创建任务，识别阶段不访问该短链

#### Scenario: 抖音网页链接
- **WHEN** 用户提交 `https://www.douyin.com/jingxuan?modal_id=6961737553342991651` 或 `https://www.iesdouyin.com/share/video/6961737553342991651/?region=CN`
- **THEN** 系统识别平台为抖音，规范化为 `https://www.douyin.com/video/6961737553342991651`

#### Scenario: 抖音非作品链接
- **WHEN** 用户提交 `https://live.douyin.com/123456` 或 `https://www.douyin.com/user/MS4wLjAB`
- **THEN** 系统拒绝提交，返回错误码 `UNSUPPORTED_URL`，提示只支持单个视频链接

#### Scenario: B 站视频链接
- **WHEN** 用户提交 `https://m.bilibili.com/video/BV1bK411W797?p=2&share_source=copy_web` 或 `https://www.bilibili.com/video/BV1bK411W797/?spm_id_from=333.1007`
- **THEN** 系统识别平台为 B 站，分别规范化为 `https://www.bilibili.com/video/BV1bK411W797?p=2` 与 `https://www.bilibili.com/video/BV1bK411W797`（去掉 `p` 以外的查询参数）

#### Scenario: B 站 av 号链接
- **WHEN** 用户提交 `https://www.bilibili.com/video/AV8903802/`
- **THEN** 系统识别平台为 B 站，规范化为 `https://www.bilibili.com/video/av8903802`

#### Scenario: B 站分享文案
- **WHEN** 用户粘贴「【物语中的人物是如何吐槽自己的OP的-哔哩哔哩】 https://b23.tv/AbCd123」
- **THEN** 系统识别平台为 B 站并创建任务，规范化为 `https://b23.tv/AbCd123`，识别阶段不访问该短链

#### Scenario: B 站非视频链接
- **WHEN** 用户提交 `https://www.bilibili.com/bangumi/play/ep123`、`https://www.bilibili.com/cheese/play/ep1`、`https://space.bilibili.com/123`、`https://live.bilibili.com/123` 或 `https://www.bilibili.com/`
- **THEN** 系统拒绝提交，返回错误码 `UNSUPPORTED_URL`，提示只支持单个视频链接

#### Scenario: B 站非法分 P 参数
- **WHEN** 用户提交 `https://www.bilibili.com/video/BV1bK411W797?p=abc` 或 `?p=0`
- **THEN** 系统忽略该 `p` 参数，规范化为 `https://www.bilibili.com/video/BV1bK411W797`

#### Scenario: 已知但未支持的平台
- **WHEN** 用户提交小红书链接
- **THEN** 系统拒绝提交，返回错误码 `PLATFORM_NOT_SUPPORTED_YET`，提示信息包含平台中文名

#### Scenario: 仿冒抖音域名
- **WHEN** 用户提交 `https://douyin.com.evil.example/video/1` 或 `https://evil-douyin.com/video/1`
- **THEN** 系统按不支持的网站拒绝，返回 `UNSUPPORTED_URL`，不发起网络请求

#### Scenario: 仿冒 B 站域名
- **WHEN** 用户提交 `https://bilibili.com.evil.example/video/BV1bK411W797`、`https://evil-bilibili.com/video/BV1bK411W797` 或 `https://evilb23.tv/AbCd123`
- **THEN** 系统按不支持的网站拒绝，返回 `UNSUPPORTED_URL`，不发起网络请求

#### Scenario: 不支持的网站
- **WHEN** 用户提交 `https://example.com/video.mp4` 或 `http://127.0.0.1:8000/`
- **THEN** 系统拒绝提交，返回错误码 `UNSUPPORTED_URL`，且不对该地址发起任何网络请求

#### Scenario: 视频号分享链接
- **WHEN** 用户提交 `https://weixin.qq.com/sph/AbCdEf1234` 或 `https://channels.weixin.qq.com/finder-preview/pages/sph?id=AbCdEf1234`
- **THEN** 系统识别平台为微信视频号并创建任务，规范化为 `https://weixin.qq.com/sph/AbCdEf1234`，识别阶段不访问该链接

#### Scenario: 视频号非视频链接与仿冒域名
- **WHEN** 用户提交 `https://channels.weixin.qq.com/platform`、`https://mp.weixin.qq.com/s/abc` 或 `https://weixin.qq.com.evil.example/sph/AbCdEf1234`
- **THEN** 系统拒绝提交，返回错误码 `UNSUPPORTED_URL`，不发起网络请求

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

### Requirement: 视频号同款匹配
系统 SHALL 在解析视频号链接时读取其分享网页公开展示的标题、作者与发布时间，在 B 站搜索同一条视频，匹配后以该 B 站视频的链接和元数据继续后续阶段，并在任务详情中注明来源。只有作者名相同、标题与文案的标题行完全相同（忽略大小写、全半角、标点，以及文案中的话题标签与 @ 提及）、且发布时间相差不超过 3 天的视频才算匹配；没有匹配或无法确定是哪一条时 MUST NOT 分析其他视频。失败说明中的标题与作者 MUST NOT 写入运行日志。系统 MUST NOT 使用微信登录状态，MUST NOT 把视频号链接交给下载器，对外请求 MUST NOT 跟随跳转。

#### Scenario: 找到同款
- **WHEN** 视频号作者在 B 站以同名账号、相同标题发布了同一条视频
- **THEN** 任务使用该 B 站视频完成分析，文档的平台与原链接为 B 站，任务详情注明来源并给出链接

#### Scenario: 没有同款
- **WHEN** B 站没有同名作者的同标题视频，或只有其他账号转载的同标题视频
- **THEN** 任务失败，错误码为 `NO_VIDEO`，说明包含作者、标题与改用上传的办法

#### Scenario: 同系列的另一期
- **WHEN** 同名作者的 B 站视频标题只差期数或个别字，例如「第二期」与「第三期」、「上」与「下」，或多出副标题；或视频号文案写了期数而 B 站标题没有
- **THEN** 不视为同款

#### Scenario: 多条视频标题相同
- **WHEN** 同名作者在 B 站有多条同标题视频
- **THEN** 只有恰好一条与视频号的发布时间相差在一天之内时才使用它，否则视为没有同款

#### Scenario: 查找失败
- **WHEN** 微信或 B 站请求失败、被限流或返回无法识别的内容
- **THEN** 任务失败，错误码为 `DOWNLOAD_FAILED`，说明是查找失败而不是没有同款，可以重试

#### Scenario: 链接失效或图文作品
- **WHEN** 视频号链接无效，或作品是图文
- **THEN** 任务失败，错误码分别为 `VIDEO_UNAVAILABLE` 与 `NO_VIDEO`

#### Scenario: 返回内容不可信
- **WHEN** 搜索结果中的视频编号不是合法的 BV 号，或微信接口返回跳转到其他地址
- **THEN** 系统忽略该结果或按失败处理，不访问其指向的地址
