模式：标准。理由：全新项目，同时涉及本机后端服务与网页前端两层，并引入多个外部依赖（yt-dlp、faster-whisper、Claude API）；不涉及认证、支付、破坏性数据迁移，故不升严格。一句话目标：用户在本机网页粘贴一个 YouTube 或 X 视频链接，几分钟内拿到一份按视频类型组织的图文 Markdown 分析文档。

> 澄清说明：需求来源为《VidLens 需求文档》（claude.ai artifact `Ja7NHsFT2YeuLmUJgGA2sB`，2026-12-18 版）。用户选定「本机服务 + 网页界面」并要求直接开工，未进行逐条追问；需求文档「待确认」中的问题由 Orchestrator 给出默认值，下文标注为「Orchestrator 决定」，用户可随时推翻。

## Why

刷到的好视频（产品演示、知识分享）散落在各平台，回看成本高、难检索，也难以快速判断「值得拿来做新项目」还是「只需沉淀要点」。MVP 先打通最短闭环：链接 → 下载 → 转写 + 截图 → AI 分类总结 → 图文 Markdown，验证这条流水线的质量和耗时是否可用。

## What Changes

- 新增一个本机运行的 Python 服务（只监听 127.0.0.1），提供 REST API 与一个无需构建步骤的网页界面。
- 新增链接解析：从分享文案中提取 URL，识别平台；MVP 支持 YouTube 与 X，其他已知平台（抖音、视频号、B 站、小红书）给出「暂不支持」提示。平台解析器为插件式注册。
- 新增视频获取：用 yt-dlp 下载视频、取元数据与人工字幕，显示进度，支持取消与重试，处理完成后默认删除原视频。
- 新增语音转文字：有人工字幕时直接用字幕，否则用本地 faster-whisper 转写，自动识别中英文，带时间戳。
- 新增关键帧截图：ffmpeg 场景切换检测 + 感知哈希去重，数量上限可配置（默认 20），每张记录时间戳。
- 新增 AI 内容分析：把转写文本与截图一次性送入 Claude 多模态模型，结构化输出类型判定（项目型/内容型 + 置信度）、按类型的分析内容和建议结论。
- 新增文档生成：按需求文档「输出文档规范」生成 Markdown（固定头部 + 按类型切换的正文 + 带时间戳的完整转写附录），截图与要点对应；可在网页预览，可下载 zip（Markdown + 图片）。
- 新增任务管理：任务状态与产物落盘在本地数据目录，网页可查看最近任务列表与单个任务进度。

## Capabilities

### New Capabilities
- `link-resolution`: 输入文本提取 URL、平台识别、元数据解析与失败原因提示（F1）。
- `video-acquisition`: 视频与字幕下载、进度、取消、重试、原视频清理（F2）。
- `transcription`: 字幕优先的带时间戳转写（F3）。
- `keyframe-extraction`: 场景切换抽帧、去重、数量上限、时间戳（F4）。
- `content-analysis`: 多模态分类、按类型结构化分析与建议（F5）。
- `report-generation`: 图文 Markdown 文档生成、预览与导出（F6 的 Markdown 部分）。
- `analysis-jobs`: 任务生命周期、本机 API 与网页界面（承载 F1–F6 的交互）。

### Modified Capabilities
（无，项目首个变更）

## 业务规则

1. 一次提交对应一个任务；任务按「解析 → 下载 → 转写 ∥ 抽帧 → 分析 → 生成文档」推进，任一步失败则任务失败并给出错误码与可读原因。
2. 输入可以是纯链接或包含链接的分享文案；取文案中第一个可识别平台的 URL。
3. 只处理白名单平台域名下的链接；其他 URL 一律拒绝，不交给下载器。
4. 视频时长超过上限（默认 30 分钟，可配置）时，在下载前拒绝。
5. 有人工字幕时优先用字幕；没有时才跑语音识别。
6. 分类结果必须是「项目型」或「内容型」二选一，附 0–1 的置信度；建议结论必须是「可作为新项目参考」或「仅作内容汇总」之一并附理由。最终决定由用户做，工具只给建议。
7. 文档里每个分析要点引用的截图必须是本次实际截取的帧，不得引用不存在的帧。

## 边界与异常

| 情况 | 期望行为 | 对应 spec 场景 |
| --- | --- | --- |
| 输入为空 / 不含 URL | 提交即拒绝，错误码 `INVALID_INPUT` | link-resolution「输入不含链接」 |
| 非白名单域名的 URL | 拒绝，`UNSUPPORTED_URL` | link-resolution「不支持的网站」 |
| 抖音 / 视频号 / B 站 / 小红书链接 | 拒绝，`PLATFORM_NOT_SUPPORTED_YET`，提示后续版本支持 | link-resolution「已知但未支持的平台」 |
| 需登录 / 私密 / 地区限制 / 已失效 | 任务失败，对应 `LOGIN_REQUIRED` / `PRIVATE_VIDEO` / `GEO_RESTRICTED` / `VIDEO_UNAVAILABLE` | link-resolution「解析失败给出原因」 |
| 视频过长 | 下载前失败，`VIDEO_TOO_LONG` | video-acquisition「超出时长上限」 |
| 同一链接重复提交 | 允许，各自独立成任务（MVP 不去重） | analysis-jobs「重复提交」 |
| 处理中用户取消 | 当前步骤尽快停下，任务变为 `cancelled`，可重试 | video-acquisition「取消下载」、analysis-jobs「取消任务」 |
| 视频没有声音 / 无语音 | 转写为空，分析仅依据画面继续，文档注明 | transcription「无语音」 |
| 画面几乎不变（场景切换很少） | 用均匀采样补足，至少 3 张 | keyframe-extraction「场景切换过少」 |
| 未配置 Claude 凭据 | 分析步骤失败，`LLM_NOT_CONFIGURED`，提示配置方法；网页健康检查提前显示 | content-analysis「未配置凭据」 |
| 模型拒答 / 输出被截断 | 任务失败，`ANALYSIS_REFUSED` / `ANALYSIS_INCOMPLETE` | content-analysis「模型拒答」 |
| 服务重启时有进行中的任务 | 重启后标记为 `failed`（`INTERRUPTED`），可重试 | analysis-jobs「服务重启」 |

## 非功能需求

| 维度 | 要求 | 如何验证 |
| --- | --- | --- |
| 性能 | 10 分钟视频全流程目标 5 分钟内（待验证，需求文档标注） | 真实视频端到端运行，记录各阶段耗时 |
| 成本 | 截图先去重再送模型；单次分析最多 20 张图 + 转写文本，一次请求 | 单元测试断言送模型的图片数 ≤ 上限 |
| 隐私 | 服务只绑定 127.0.0.1；数据只存本地数据目录；不上传除 Claude API 外的任何地方 | 配置测试 + 代码审查 |
| 安全 | 只下载白名单域名；文件下载接口防目录穿越；网页渲染 Markdown 时禁用原始 HTML | 安全场景测试 |
| 合规 | 定位个人分析；原视频处理完默认删除 | 测试断言完成后视频文件不存在 |
| 可扩展 | 新增平台只需新增一个解析器并注册，不改主流程 | 代码结构审查 |
| 可观测 | 每个任务记录各阶段开始/结束时间与错误；服务日志输出到控制台 | 任务 JSON 中有阶段耗时 |

## 明确不做（MVP 范围外）

- 抖音、微信视频号、B 站、小红书的下载（只识别并提示）；本地视频上传兜底（V2）。
- PDF / Word 导出（V1）；历史记录的筛选、搜索、用户标记（V1，F7）；手动增删截图（V1）。
- 多用户、登录、云端部署、移动端客户端（Flutter / Compose 留到后续）。
- 多视频对比、知识库检索、分享（V3）。
- 「做新项目」一键生成需求草稿（V2）。
- 用户自带 cookies 以外的反爬绕过手段。

## 验收方式

- 用户：本机启动服务，浏览器打开页面，粘贴一个 YouTube 产品演示链接和一个知识类链接，分别得到项目型和内容型文档，截图与要点对应，可下载 zip。
- 自动化：单元测试覆盖解析、错误映射、抽帧选择与去重、字幕解析、分析请求构造与结果校验、文档渲染、任务状态机和 API；集成测试用 ffmpeg 生成的测试视频跑通抽帧；端到端测试（需网络与凭据，默认跳过）跑真实链接。

## 追问中的决策（Orchestrator 决定，用户可推翻）

| 决策 | 备选 | 选择理由 | 记录位置 |
| --- | --- | --- | --- |
| 形态：本机 Python 服务 + 网页 | 服务端 + Flutter / 纯命令行 | 用户选定 | design.md D1 |
| 处理在本地完成 | 云端服务 | 个人自用、隐私要求，本机 Apple Silicon 24GB 足够跑转写 | design.md D1 |
| 语音识别：faster-whisper 本地，默认 `small` 模型 | 云端 ASR API | 免费、离线、中英文效果足够；模型可配置 | design.md D4 |
| 多模态模型：Claude `claude-opus-5-5`，可配置 | 其他厂商 | 默认最新 Opus；一次请求完成分类与分析 | design.md D6 |
| 时长上限 30 分钟、截图上限 20 张 | — | 控制成本与耗时，均可配置 | design.md D5 |
| 文档存本机数据目录 | 云盘 / Notion / 飞书 | MVP 先本地，同步留后续 | design.md D7 |
| 任务存 JSON 文件，不引入数据库 | SQLite | MVP 只需列表与详情；V1 做筛选时再评估 SQLite | design.md D7 |

## 待确认

- 性能目标「10 分钟视频 5 分钟内」是否达标 — 由端到端实测回答；在此之前假设 `small` 模型可达标。
- Claude 凭据 — 需用户在本机执行 `ant auth login` 或设置 `ANTHROPIC_API_KEY`；在此之前分析步骤用模拟客户端测试。

## 风险

- YouTube / X 反爬策略变化频繁，yt-dlp 需要随时升级；YouTube 可能需要 JS 运行时（本机已有 Node）或 cookies。提供 `VIDLENS_COOKIES_FROM_BROWSER` 配置兜底。
- 流程落地清单当前缺项：没有远程仓库与 CI 运行环境（仓库已提交 GitHub Actions 配置，但只能本地预检）；没有 Claude 凭据，真实分析无法在本次验证。验证报告会如实标注为「本地预检」。

## Impact

- 新增代码：`pyproject.toml`、`src/vidlens/**`（含 `web/static/`）、`tests/**`、`.github/workflows/ci.yml`、`AGENTS.md`、`CLAUDE.md`。
- 新增依赖：fastapi、uvicorn、yt-dlp、faster-whisper、anthropic、pydantic、pillow、imagehash、markdown-it-py；开发依赖 pytest、ruff、mypy、httpx。
- 系统依赖：ffmpeg / ffprobe（本机已有 8.0.1）。
- 本地数据目录：默认 `./data`（加入 .gitignore）。
