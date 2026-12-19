# 设计：add-bilibili

## 背景与调研结论（2026-12-19 在用户 Mac 上实测，yt-dlp 2026.12.12）

| 测试内容 | 结果 |
| --- | --- |
| 内置 `BiliBili` 提取器，不带 cookies，读热门视频 `BV1TUUezEE71` | 成功。拿到了 `title`、`uploader`、`duration`、`upload_date`、`thumbnail` 和 `webpage_url`。格式有 360p 到 1080p，每档都有 av01、avc1、hvc1 三种编码。字幕为空（B 站字幕要登录才能拿到）。 |
| 按现有格式串 `bv*[height<=720]+ba/b[height<=720]/b` 下载 | 选中的是 720p AV1 加 AAC，7 MB 用了约 4 秒。本机 ffmpeg 能用 AV1 解码抽帧。 |
| 多 P 视频 `BV1bK411W797`（2020 年）不带 `p`，加 `noplaylist` | id 为 `BV1bK411W797_p1`，标题是「… p01 Staple Stable/战场原+羽川」，时长 90.3 秒 |
| 同一视频带 `?p=2` | id 为 `BV1bK411W797_p2`，标题含「p02」，时长 97.9 秒 |
| 多 P 视频不带 `p`，也不加 `noplaylist` | 返回整个合集（`_type=playlist`），没有时长（见提取器源码中的 `is_anthology` 分支） |
| `av8903802` | 成功，`webpage_url` 仍是 av 形式 |
| 老视频 `BV1GJ411x7h7` | 报错「This video may be deleted or geo-restricted」，当前映射会把它判成 `GEO_RESTRICTED` |
| `b23.tv/BV…`、`b23.tv/av…` | 302 跳到 `www.bilibili.com/video/…`，`p` 参数被丢掉 |
| `b23.tv/ep123` | 302 跳到 `www.bilibili.com/bangumi/play/ep123` |
| 不存在的短链 `b23.tv/zzzzzzz` | 返回 200，不发生跳转 |
| `allowed_extractors=["bilibili"]` | 只加载 `BiliBili` 这一个提取器，不会加载番剧、空间、直播等提取器 |

## D1 架构

```
parse_input ──▶ ResolvedLink(platform=bilibili, url=规范链接或 b23 短链)      （不联网）
                      │
RoutingSource ─▶ YtDlpSource（与 YouTube、X、抖音共用）
                      │ _base_opts: allowed_extractors=["bilibili"], noplaylist=True,
                      │            format_sort=["vcodec:h264"]（只对 B 站生效）
                      │ 构造 YoutubeDL 后 add_info_extractor(BilibiliShortIE())
                      ▼
        ┌─ b23.tv/<code> ─▶ BilibiliShortIE：跟随跳转 → 校验 → url_result(规范链接, "BiliBili")
        └─ www.bilibili.com/video/… ─▶ 内置 BiliBili 提取器
                      ▼
                yt-dlp 原有下载流程（进度钩子、取消、清理、错误映射）
```

理由：

- 内置提取器已能稳定拿到元数据和视频，自己只需补「短链展开 + 校验」这一小段。
- 新增平台只要加一个处理器，加上 `_base_opts` 里一处按平台区分的选项，抖音用的 `extra_extractors` 机制可以直接复用。

## D2 模块与文件

| 文件 | 内容 | Owner |
| --- | --- | --- |
| `models.py` | `SUPPORTED_PLATFORMS` 加入 `Platform.BILIBILI` | Orchestrator（契约） |
| `sources/bilibili.py`（新） | `_BilibiliHandler`：domains、`normalize()`、`extractor_names=["bilibili"]`、`extra_extractors=[BilibiliShortIE]`；纯函数 `canonical_video_url(url) -> str \| None`，供 `normalize` 和短链校验共用；导入即注册 | backend |
| `sources/bilibili_ie.py`（新） | `BilibiliShortIE(InfoExtractor)` | backend |
| `sources/url.py` | 把 B 站移出「已知未支持」；导入 `sources.bilibili`；不支持提示和单视频提示改为与平台无关的写法 | backend |
| `sources/ytdlp.py` | 导入 `sources.bilibili` 注册；B 站专用选项 `noplaylist`、`format_sort`；B 站的 `VideoMeta.url` 取 `webpage_url`；`_ERROR_MAP` 新增限流、「已删除或地区受限」、「registered users」三条 | backend |
| `wiring.py` | `Platform.BILIBILI: ytdlp_source` | backend |
| `web/static/app.js`、`index.html`、`README.md` | 文案加入 B 站；`PLATFORM_LABELS` 加 `bilibili` | backend |
| `tests/canary/test_canary.py` | B 站多 P 样例：解析、下载、抽帧 | backend |

## D3 链接规范化（处理器 `normalize`，不联网）

`b23.tv` 短链只由 `normalize` 处理；`canonical_video_url` 只认视频页，`normalize` 与短链提取器的跳转校验共用它。

domains 包括 `bilibili.com`、`www.bilibili.com`、`m.bilibili.com`、`b23.tv`。

| 输入 | 输出 |
| --- | --- |
| `b23.tv/<code>`，code 匹配 `[A-Za-z0-9]{4,16}` | `https://b23.tv/<code>`，丢掉查询参数 |
| 主机为 `bilibili.com`、`www.bilibili.com` 或 `m.bilibili.com`，路径为 `/video/BV<10 位字母数字>`（可带末尾 `/`） | `https://www.bilibili.com/video/BV…`。BV 号区分大小写，原样保留，前缀统一写成 `BV`。 |
| 同上，路径为 `/video/av<数字>`，`av` 不区分大小写 | `https://www.bilibili.com/video/av<数字>` |
| 以上两种带 `p=N`，N 为 1 到 9999 的整数 | 在末尾加 `?p=N`。其他查询参数丢掉；`p` 不合法时忽略。 |
| 其他（`/bangumi/`、`/cheese/`、`/festival/`、根路径、`b23.tv` 的非法 code） | `None`，结果为 `UNSUPPORTED_URL` |

`url.py` 中：

- `live.`、`space.`、`t.` 等 `bilibili.com` 子域不在 domains 里。它们会命中现有的「受支持平台的子域」检查，返回 `UNSUPPORTED_URL`「只支持单个视频的链接」。
- 仿冒域名（`bilibili.com.evil.example`、`evil-bilibili.com`、`evilb23.tv`）不匹配任何规则，返回通用的 `UNSUPPORTED_URL`。
- 单视频提示原文是「只支持单个视频的链接（如 watch?v=、/shorts/、/status/ 等），不支持频道页或播放列表。」，改为「只支持单个视频的链接，不支持频道页、主页、播放列表、直播或番剧等页面。」。
- 通用不支持提示里的平台列表改为「YouTube、X（Twitter）、抖音和 B 站」。

## D4 短链提取器 `BilibiliShortIE`

- `IE_NAME = "vidlens:bilibili-short"`，`_VALID_URL` 为 `https?://b23\.tv/(?P<id>[A-Za-z0-9]{4,16})/?$`。
- 用 `_request_webpage(url, headers={UA})` 发请求，取 `urlh.url` 后立即 `close()`，不读取响应内容。
- 校验跳转结果：
  - 最终主机仍是 `b23.tv`，说明没有发生跳转，抛 `VIDEO_UNAVAILABLE`「该 B 站短链接无效或已过期」。
  - `canonical_video_url(final_url)` 为 `None`，抛 `UNSUPPORTED_URL`「该短链接没有指向 B 站的单个视频（番剧、直播、空间等暂不支持）」。
  - 校验通过时返回 `self.url_result(canonical, ie="BiliBili", video_id=…)`。
- 错误沿用抖音的做法，通过 `VidLensExtractorError` 传递，`_map_ydl_error` 会把它解包。这个类目前定义在 `douyin_ie.py` 中，直接导入复用，不另建。

## D5 yt-dlp 选项（只对 B 站生效）

- `noplaylist=True`：解析和下载都只取单 P，不带 `p` 时取第 1 P。下载阶段原本就设了这个选项，这次补到解析阶段。
- `format_sort=["vcodec:h264"]`：在 720p 以内优先选 H.264。依据是 AV1 软解慢，部分 ffmpeg 构建也不带 AV1 解码器。格式串不变，所以没有 H.264 时仍会退到其他编码。
- 不改 YouTube、X、抖音的选项。

## D6 错误码表（不新增错误码，没有 API 变更）

| 情况 | 错误码 | 说明 |
| --- | --- | --- |
| B 站非视频链接、短链跳到非视频页 | `UNSUPPORTED_URL` | 只支持单个视频 |
| 短链不存在或已过期 | `VIDEO_UNAVAILABLE` | 短链接无效或已过期 |
| 原文含「deleted or geo-restricted」 | `VIDEO_UNAVAILABLE` | 「该视频可能已被删除，或在当前地区不可观看。」这一条排在通用 geo 映射之前。 |
| 原文含「rate limit」「HTTP Error 412」「Precondition Failed」 | `DOWNLOAD_FAILED` | 「平台提示请求太频繁（被限流），请过几分钟再重试。」 |
| 原文含「registered users」 | `LOGIN_REQUIRED` | 并入现有「需要登录」那一条，说明文字不变 |
| 超过时长上限 | `VIDEO_TOO_LONG` | 沿用 |

向后兼容与回滚：

- B 站链接以前返回 `PLATFORM_NOT_SUPPORTED_YET`，不会创建任务，所以没有历史任务受影响。
- 回滚后，已创建的 `platform=bilibili` 任务仍可读取（这个枚举值早已存在），只是不能重试。
- 三条新的错误映射是通用的：其他平台出现同样的原文时，说明会更准确，错误码不变的情况为主。唯一的变化是「deleted or geo-restricted」从 `GEO_RESTRICTED` 改为 `VIDEO_UNAVAILABLE`。这句原文只有 B 站提取器会给出。

## D7 测试替身

- `canonical_video_url` 和 `normalize` 是纯函数，用参数化单测覆盖 D3 表格的每一行，以及仿冒域名。
- `BilibiliShortIE`：monkeypatch `_request_webpage`，返回带 `url` 的假响应，覆盖四种情况：跳到视频、跳到番剧、跳到外站、未跳转。还要断言没有调用响应的 `read`。
- `YtDlpSource`：用现有的假 `ydl_factory`，断言 B 站的 opts 包含 `allowed_extractors=["bilibili"]`、`noplaylist`、`format_sort`，并注册了 `BilibiliShortIE`；YouTube、X、抖音的 opts 里没有这些键。另外断言 B 站的 `VideoMeta.url` 取 `webpage_url`。
- `_map_ydl_error`：给 D6 的每条原文各写一条用例。
- 真实网络：`tests/canary` 的 B 站用例（带 `network` 标记）。

## D8 巡检风险

GitHub 托管机器在海外，B 站可能对数据中心 IP 限流（412）或限制地区。先在 PR 巡检中验证；如果托管机器上稳定失败，参照 YouTube 人机验证的处理办法：CI 上记为跳过并写明原因，本机巡检严格判失败，同时改 maintenance-automation 规范里对应的场景，然后再合并。

**实测结果（PR #18，canary run 50494679124）**：ubuntu 与 macOS 托管机器都在第一次请求视频页时收到 `HTTP Error 412: Precondition Failed`。这说明是限流，不是代码问题。同一次运行里抖音、X 都通过。所以启用降级方案：

- `tests/canary/test_canary.py::_bilibili_download` 遇到限流（`DOWNLOAD_FAILED` 且说明含「频繁」）时，按 0、15、45 秒的间隔共尝试 3 次，仍失败就记为 skip 并写明原因。
- 本机巡检脚本设置 `VIDLENS_CANARY_STRICT_BILIBILI=1`，这时同样的情况判为失败。
- 限流以外的错误照常判失败。
- maintenance-automation 规范同步：新增「B 站限流」「本机 B 站限流」两个场景，「本机定时巡检」需求改为对 B 站同样严格。
- 离线单测：`tests/canary/test_canary_logic.py` 覆盖默认跳过、严格模式失败、其他错误不跳过三种情况。

## D9 安全

- 识别阶段不联网，只有通过 D3 白名单的链接才会进入提取器。
- `allowed_extractors=["bilibili"]` 只加载 `BiliBili`。内置提取器遇到站内跳转（如跳到番剧）时会返回 `url_result`，但没有可用的提取器去接，任务会以错误结束，不会访问别的地址。
- 短链跳转后的主机和路径都要过 D3 校验。yt-dlp 网络层会自动跟随跳转，这一点无法关闭，但跳转目标的内容不会被读取。不读取 cookies，不携带任何凭据。
- B 站返回的标题、UP 主等文本只作为数据写入 JSON 和 Markdown，网页沿用 textContent 显示。

## 审查结论（④ 轻审，Orchestrator）

- API 契约：没有新端点和新错误码，只扩充了 `SUPPORTED_PLATFORMS`。通过。
- 数据模型：沿用 `VideoMeta`，不需要迁移。通过。
- 安全：见 D9。通过。
- 兼容与回滚：见 D6。通过。
- 风险：yt-dlp 的 B 站提取器会随 B 站改版而失效，依赖每日 yt-dlp 升级 PR 和每周巡检及时发现（D8）。接受。
