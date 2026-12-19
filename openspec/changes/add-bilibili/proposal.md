模式：标准。理由：新增一个视频平台，需要同时改链接识别、视频获取、错误说明、网页文案和定时巡检。它还带来一类新的外部输入：`b23.tv` 短链跳转后的地址。不读取浏览器 cookies，不涉及账号、支付或数据迁移，所以不升到严格模式。一句话目标：用户粘贴 B 站视频链接或 App 分享文案，就能得到和 YouTube、X、抖音同样的分析文档，不需要任何额外设置。

> 澄清结论（用户已于 2026-12-19 确认）：
> - 多 P 视频的链接带 `?p=N` 时分析第 N P，不带时分析第 1 P。
> - 番剧、课程、直播、空间、动态、收藏夹直接拒绝。
> - 每周巡检加入一个 B 站样例。

## Why

用户想分析 B 站视频。2026-12-19 在用户的 Mac 上实测，yt-dlp 2026.12.12 自带的 B 站提取器不用登录，就能拿到标题、UP 主、时长、发布日期和封面，并能下载 720p 视频。只有两处不够用：

- App 分享文案里的 `b23.tv` 短链，内置提取器不处理。
- 多 P 视频不带 `p` 参数时，内置提取器返回的是整个合集。

## What Changes

- **新增受支持平台 B 站。** 能识别的链接有：
  - `www.bilibili.com/video/BV…` 和 `…/av…`
  - `m.bilibili.com/video/…`
  - `b23.tv` 短链
  - 包含以上链接的分享文案
- **短链在获取阶段展开。** 新增一个短链提取器，展开后的地址必须是 B 站单个视频页才会继续，然后交给 yt-dlp 内置的 B 站提取器。
- **多 P 视频。** 链接带 `?p=N` 时取第 N P，不带时取第 1 P。报告标题沿用 yt-dlp 给出的「标题 pNN 分 P 名」。
- **下载格式。** 优先选 H.264 编码，720p 以内，减少 AV1 解码带来的兼容和速度问题。
- **报错说明。** B 站会出现的几种错误都给出中文说明：
  - 限流
  - 视频「可能已删除或地区受限」
  - 需要登录
- **文案。** 网页、错误提示和 README 的支持平台列表加入 B 站。
- **巡检。** 定时巡检（CI 和本机）加入 B 站多 P 样例。

## Capabilities

### New Capabilities

无

### Modified Capabilities

- `link-resolution`：B 站从「已知但未支持」改为受支持平台，并新增 B 站链接识别规则。
- `video-acquisition`：新增「B 站视频获取」需求，覆盖短链展开、多 P 和错误说明。
- `maintenance-automation`：定时真实平台巡检加入 B 站样例。

## Impact

- 代码：
  - `src/vidlens/models.py`（契约，`SUPPORTED_PLATFORMS`）
  - `src/vidlens/sources/`：新增 `bilibili.py`、`bilibili_ie.py`，修改 `url.py`、`ytdlp.py`
  - `src/vidlens/wiring.py`
  - `src/vidlens/web/static/`
  - `README.md`
  - `tests/`
- 依赖：不新增，继续使用 yt-dlp 内置的 `BiliBili` 提取器。
- API：没有新端点，也没有新错误码。B 站链接以前返回 `PLATFORM_NOT_SUPPORTED_YET`，现在会正常创建任务。

## 业务规则（Orchestrator 决定，可推翻）

1. 只支持普通投稿视频。以下几类返回 `UNSUPPORTED_URL`，提示「只支持单个视频的链接」：
   - 番剧、电影：`/bangumi/`
   - 课程：`/cheese/`
   - 直播：`live.bilibili.com`
   - UP 主空间：`space.bilibili.com`
   - 动态：`t.bilibili.com`
   - 收藏夹、合集列表
2. 文档里的「原链接」是 `https://www.bilibili.com/video/<BV 或 av 号>`，分 P 时带 `?p=N`。即使用户提交的是短链，也写成这个形式。
3. 不读取浏览器 cookies，所以拿不到 B 站字幕，文字稿一律走语音识别。用户自己设置了 `VIDLENS_COOKIES_FROM_BROWSER` 时，沿用现有逻辑。
4. 时长上限沿用全局设置，默认 30 分钟。按所选的那一 P 的时长判断。

## 明确不做

- 不支持番剧、电影、课程、直播、互动视频的分支选择、合集或整个多 P 一次性分析。
- 不下载弹幕和评论。
- 不读取浏览器 cookies，不支持会员专享或充电专属视频。
- 不改 YouTube、X、抖音、本地上传的任何行为。
- 不支持微信视频号和小红书，它们仍是「已知但未支持」。
