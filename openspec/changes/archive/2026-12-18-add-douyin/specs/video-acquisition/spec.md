## ADDED Requirements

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
