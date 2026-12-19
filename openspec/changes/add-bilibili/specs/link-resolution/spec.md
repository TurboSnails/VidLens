## MODIFIED Requirements

### Requirement: 平台识别与白名单
系统 SHALL 只处理受支持平台的链接。受支持平台为 YouTube（含 youtu.be、m.youtube.com、shorts 链接）、X（x.com、twitter.com、mobile.twitter.com）、抖音（v.douyin.com 短链、www.douyin.com/video/<id>、带 modal_id 参数的 douyin.com 链接、iesdouyin.com 分享页链接）与 B 站（www.bilibili.com / bilibili.com / m.bilibili.com 的 `/video/BV…` 与 `/video/av…`、b23.tv 短链）。微信视频号、小红书为「已知但未支持」平台。抖音、B 站域名下不是单个视频的链接（如直播、用户主页、搜索页、番剧、课程、动态）SHALL 以 `UNSUPPORTED_URL` 拒绝。其他域名一律视为不支持，且 MUST NOT 被交给下载器访问。链接识别阶段 MUST NOT 发起网络请求（抖音、B 站短链在视频获取阶段展开）。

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
- **WHEN** 用户提交视频号或小红书链接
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
