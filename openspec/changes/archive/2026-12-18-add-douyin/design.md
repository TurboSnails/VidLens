# 设计：add-douyin

## 背景与调研结论（2026-12-18 实测）

| 途径 | 结果 |
| --- | --- |
| yt-dlp 2026.12.12 内置 `Douyin` 提取器，无 cookies | 失败：`Fresh cookies (not necessarily logged in) are needed`（web detail 接口 403） |
| `GET https://www.iesdouyin.com/share/video/<id>/`，iPhone Safari UA，无 cookies | 200，HTML 内 `window._ROUTER_DATA = {...}`，`loaderData["video_(id)/page"].videoInfoRes.item_list[0]` 含 `aweme_id`、`desc`、`author.nickname`、`create_time`（Unix 秒）、`video.duration`（毫秒）、`video.cover`、`video.play_addr.url_list` |
| 下载 `play_addr.url_list[0]`（`aweme.snssdk.com/aweme/v1/playwm/?video_id=…`） | 302 到 `*.douyinvod.com`，`video/mp4`，文件头 `ftypisom` |
| `GET https://v.douyin.com/<code>/` | 302 到 `https://www.iesdouyin.com/share/video/<id>/?…` |
| 已删除 / 私密作品的分享页 | `item_list` 为空，`filter_list[0]` 含 `filter_reason`、`notice`（如「抱歉，作品不见了」）、`detail_msg` |

样例视频：`6961737553342991651`（19.8 秒，公开）。

## D1 架构：作为 yt-dlp 自定义提取器接入

```
parse_input ──▶ ResolvedLink(platform=douyin, url=短链或规范链接)        （不联网）
                       │
RoutingSource ─▶ YtDlpSource（与 YouTube、X 共用）
                       │ _base_opts: allowed_extractors = []（不加载任何内置提取器）
                       │ 构造 YoutubeDL 后 add_info_extractor(DouyinShareIE())
                       ▼
                DouyinShareIE._real_extract
                   ├─ 短链：_request_webpage 跟随跳转 → 校验最终 URL → 作品编号
                   ├─ GET 分享页（手机 UA）→ parse_share_page(html) → info dict
                   └─ formats=[{url: play_addr, ext: mp4, http_headers: {UA}}]
                       ▼
                yt-dlp 原有下载流程（进度钩子、取消、分片清理、错误映射）
```

理由：复用 `YtDlpSource` 已经过测试与巡检的下载、进度、取消、清理、时长检查与错误映射，新代码只有「分享页 → info dict」这一段；不引入新的运行时依赖（HTTP 走 yt-dlp 自带网络层）。

备选（不采用）：用 httpx 写独立 `DouyinSource`。需要把 httpx 从开发依赖升为运行时依赖，并重写进度、取消、断点清理，重复且易错。

## D2 模块与文件

| 文件 | 内容 | Owner |
| --- | --- | --- |
| `models.py` | `SUPPORTED_PLATFORMS` 加入 `Platform.DOUYIN` | Orchestrator（契约） |
| `sources/douyin.py`（新） | `_DouyinHandler`：domains、`normalize()`、`extractor_names=[]`、`extra_extractors=[DouyinShareIE]`；导入即注册 | backend |
| `sources/douyin_ie.py`（新） | `DouyinShareIE(InfoExtractor)`；纯函数 `parse_share_page(html, video_id) -> dict`；常量（UA、视频主机白名单） | backend |
| `sources/base.py` | `PlatformHandler` 增加 `extra_extractors` 属性；YouTube、X 处理器设为空列表 | backend |
| `sources/url.py` | 抖音移出「已知未支持」；受支持平台子域但无处理器匹配 → `UNSUPPORTED_URL`；不支持提示文案加入抖音 | backend |
| `sources/ytdlp.py` | 导入 `sources.douyin` 注册；构造 YoutubeDL 后注册 `extra_extractors`；`_map_ydl_error` 先解包 `VidLensExtractorError`；抖音 `VideoMeta.url` 用 info 的 `webpage_url` | backend |
| `wiring.py` | `Platform.DOUYIN: ytdlp_source` | backend |
| `web/static/app.js`、`index.html`、`README.md` | 文案加入抖音 | backend（文案小改，同一 Agent） |
| `tests/canary/test_canary.py` | 抖音样例：解析 + 下载 + 抽帧 | backend |

## D3 链接规范化（`normalize`，不联网）

domains：`douyin.com`、`www.douyin.com`、`m.douyin.com`、`v.douyin.com`、`iesdouyin.com`、`www.iesdouyin.com`。

| 输入 | 输出 |
| --- | --- |
| `https://v.douyin.com/<code>/`（code 为 `[A-Za-z0-9_-]{4,32}`） | `https://v.douyin.com/<code>/` |
| `…douyin.com/video/<数字id>`、`…douyin.com/note/<数字id>` | `https://www.douyin.com/video/<id>`（图文在提取阶段判定） |
| 任意 douyin.com 路径带 `modal_id=<数字id>` | `https://www.douyin.com/video/<id>` |
| `…iesdouyin.com/share/video/<id>/…`、`/share/note/<id>/` | `https://www.douyin.com/video/<id>` |
| 其他（`/user/…`、`/search/…`、根路径） | `None` → `UNSUPPORTED_URL` |

`url.py`：先查受支持处理器（精确主机名），再查「已知未支持」。主机是 `douyin.com` / `iesdouyin.com` 的子域却不在 domains 中（如 `live.douyin.com`）→ `UNSUPPORTED_URL`「只支持单个视频的链接」。仿冒域名（`douyin.com.evil.example`、`evil-douyin.com`）不匹配任何规则 → 通用 `UNSUPPORTED_URL`。

## D4 提取器 `DouyinShareIE`

- `IE_NAME = "vidlens:douyin"`；`_VALID_URL` 匹配 D3 的两种规范形式（短链、`www.douyin.com/video/<id>`）。
- 短链：`_request_webpage(url, headers={UA})` 后取 `urlh.url`；最终主机必须是 `iesdouyin.com` / `douyin.com` 或其子域，且路径匹配 `/share/(video|note)/<id>` 或 `/video/<id>`、`/note/<id>`，否则抛 `UNSUPPORTED_URL`「该短链接没有指向抖音作品」，不读取响应内容。
- 分享页：`_download_webpage("https://www.iesdouyin.com/share/video/<id>/", headers={UA})`。
- `parse_share_page(html, video_id)`（纯函数，离线可测）：
  - 找不到 `window._ROUTER_DATA` 或 JSON 结构不符 → `DOWNLOAD_FAILED`「抖音页面结构可能已改版，暂时无法解析，请稍后重试或反馈」。
  - `item_list` 为空且 `filter_list` 有记录 → `VIDEO_UNAVAILABLE`「该抖音作品无法观看：<notice>（<detail_msg>）」。
  - 作品有 `images` 非空，或没有 `video.play_addr.url_list` → `NO_VIDEO`「该抖音作品是图文，暂只支持视频作品」。
  - 视频地址：取 `url_list` 中第一个通过校验的地址（https，主机为 `snssdk.com`、`douyinvod.com`、`amemv.com`、`douyin.com`、`iesdouyin.com`、`zjcdn.com` 或其子域）；都不通过 → `DOWNLOAD_FAILED`。
  - 返回 info：`id`、`title`（`desc` 去首尾空白，空则「抖音作品 <id>」）、`uploader`（昵称）、`duration`（毫秒 / 1000）、`timestamp`（create_time）、`upload_date`（按 Asia/Shanghai 换算 `YYYYMMDD`）、`thumbnail`（cover 第一个地址）、`webpage_url`（`https://www.douyin.com/video/<id>`）、`formats=[{"url", "ext": "mp4", "format_id": "share", "http_headers": {"User-Agent": UA}}]`。
- 错误传递：`VidLensExtractorError(ExtractorError)` 携带 `VidLensError`，`expected=True`；yt-dlp 把它包成 `DownloadError(exc_info=…)`，`_map_ydl_error` 先从 `exc_info[1]`（及 `__cause__`）中取出原始 `VidLensError` 原样返回，保留抖音给出的原因文本。其余网络错误走现有关键词映射，兜底 `DOWNLOAD_FAILED`。

## D5 错误码表（无新增错误码，无 API 变更）

| 情况 | 错误码 | HTTP（提交时） |
| --- | --- | --- |
| 抖音非作品链接、跳转到非抖音地址 | `UNSUPPORTED_URL` | 400 / 任务失败 |
| 作品不可见 | `VIDEO_UNAVAILABLE` | 任务失败 |
| 图文作品 | `NO_VIDEO` | 任务失败 |
| 页面改版、视频地址不合规、网络错误 | `DOWNLOAD_FAILED` | 任务失败 |
| 超过时长上限 | `VIDEO_TOO_LONG` | 任务失败 |

向后兼容：`PLATFORM_NOT_SUPPORTED_YET` 不再用于抖音；已有历史任务不受影响（此前抖音链接不会创建任务）。回滚到旧版本后，`platform=douyin` 的历史任务仍可读取（枚举值早已存在），只是不能重试。

## D6 测试替身

- `parse_share_page`：手写最小 `_ROUTER_DATA` 样本（正常、filter_list、图文、缺字段、非法视频主机），不提交真实页面 HTML。
- `DouyinShareIE` 网络部分：用 yt-dlp `InfoExtractor` 的 `_download_webpage` / `_request_webpage` monkeypatch 覆盖短链跳转校验。
- `YtDlpSource`：现有假 `ydl_factory` 增加 `add_info_extractor` 记录；断言抖音任务注册了 `DouyinShareIE`、`allowed_extractors == []`，YouTube / X 不注册额外提取器。
- 真实网络：`tests/canary` 抖音用例（`network` 标记），CI 与本机巡检都会运行。

## D7 巡检风险

GitHub 托管机器在海外数据中心，抖音分享页可能对其限流或返回不同内容。首次在 PR 巡检中验证：若托管机器上稳定失败，则比照 YouTube 人机验证的处理——CI 上记为跳过并写明原因、本机巡检严格判失败，并同步修改 maintenance-automation 规范中的场景后再合并。

## D8 安全

- 识别阶段不联网；只有通过 D3 白名单的链接进入提取器。
- 短链跳转目标与视频地址均有主机校验；不读取浏览器 cookies，不携带任何凭据。
- 抖音返回的文本（标题、作者、原因）只作为数据写入 JSON 与 Markdown，网页沿用 textContent 显示。

## 审查结论（④ 轻审，Orchestrator）

- API 契约：无新端点、无新错误码；仅 `SUPPORTED_PLATFORMS` 扩充。通过。
- 数据模型：沿用 `VideoMeta`；无迁移。通过。
- 安全：见 D8；跳转目标在 yt-dlp 网络层会被请求一次（无法关闭自动跳转），但不读取内容、不进入后续处理，已在规范中如实表述。通过。
- 兼容与回滚：见 D5。通过。
- 风险：分享页为非官方接口，改版即失效——由巡检（D7）发现。接受。
