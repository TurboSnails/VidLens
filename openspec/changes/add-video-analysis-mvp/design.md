## Context

仓库目前只有 README，没有任何代码（见 proposal.md - Why）。本机环境：macOS Apple Silicon、24GB 内存、ffmpeg 8.0.1、Node 24、uv 0.12；Python 3.12 / 3.13 / 3.14 可用。没有 `ant` CLI，也没有 `ANTHROPIC_API_KEY`。没有远程仓库与 CI 运行环境。

需求范围以 proposal.md 与 `specs/` 下 7 个能力为准，本文只写「怎么做」。

## Goals / Non-Goals

**Goals:**
- 一个 `uv run vidlens` 就能启动的本机服务，打开浏览器即可使用。
- 流水线各阶段是独立模块，有清晰的输入输出类型，可以单独测试、单独替换（例如以后换语音识别引擎或加新平台）。
- 所有外部依赖（yt-dlp、whisper、ffmpeg、Claude）都包在适配层后面，单元测试不触网、不下载模型。

**Non-Goals:**
- 不做前端构建链（无 React/Vite），页面是静态 HTML + 原生 JS。V1 若界面复杂度明显上升再评估。
- 不做并发处理多个任务、不做任务优先级。
- 不做数据库与迁移。

## Decisions

### D1 形态：单进程本机服务（FastAPI + 后台工作线程）
- FastAPI 提供 API 与静态页面，uvicorn 只绑定 `127.0.0.1`（默认端口 8765，`VIDLENS_PORT` 可改）。
- 一个后台工作线程从队列中按序取任务执行（spec：串行执行）。流水线步骤是阻塞的 CPU/IO 操作（ffmpeg 子进程、whisper 推理、yt-dlp），放线程里比 asyncio 简单。
- 备选：Celery/RQ + Redis —— 个人自用、单机串行，额外服务不值得。

### D2 代码结构（单 Python 包，src 布局）

```text
pyproject.toml
src/vidlens/
  __main__.py          # `vidlens` 命令入口：启动 uvicorn
  config.py            # Settings：从环境变量读取，全部有默认值
  errors.py            # ErrorCode 枚举 + VidLensError(code, message)
  models.py            # 共享领域模型（契约，单一 owner）：VideoMeta, Transcript, Frame, Job, JobStage...
  analysis_schema.py   # 模型结构化输出的 Pydantic 模型（契约，单一 owner）
  sources/             # F1/F2 平台适配，插件式
    base.py            # SourceResolver 协议 + 注册表
    url.py             # 从文本提取 URL、平台识别、白名单
    ytdlp.py           # 基于 yt-dlp 的元数据解析、下载、字幕、错误映射
    youtube.py, x.py   # 各平台：域名、链接规范化、时间戳链接格式
  media/
    subtitles.py       # WebVTT 解析与清理（F3）
    transcribe.py      # faster-whisper 适配（F3）
    keyframes.py       # 场景检测、抽帧、去重、上限选择（F4）
    ffmpeg.py          # ffmpeg/ffprobe 子进程薄封装
  analysis/
    prompt.py          # 构造多模态请求内容
    analyzer.py        # Claude 调用、拒答/截断处理、结果校验（F5）
  report/
    markdown.py        # 渲染 Markdown（F6）
    export.py          # zip 打包、安全 HTML 预览
  jobs/
    store.py           # 任务 JSON 读写（原子写入）
    pipeline.py        # 串起各阶段：Stage 编排、进度、取消
    manager.py         # 队列、工作线程、取消/重试、启动时恢复
  api/
    app.py             # FastAPI 应用工厂、路由、错误处理
  web/static/          # index.html, app.js, styles.css
tests/                 # 与模块一一对应；fixtures/ 放测试 VTT、ffmpeg 生成的测试视频
```

- `models.py`、`analysis_schema.py`、`errors.py`、`config.py` 是契约文件，由 T1 产出，后续任务只读；需要改动时回报 Orchestrator。
- 每个阶段对外是一个函数或小类，接收 `CancelToken`（`threading.Event` 包装）和 `ProgressCallback`，便于在 pipeline 中统一取消与进度。

### D3 链接解析与下载：yt-dlp（Python API）
- 依赖 `yt-dlp[default]`（带 YouTube JS 挑战求解组件）。YouTube 需要 JS 运行时，本机只有 Node，所以 `js_runtimes` 配置为 `{"node": {}, "deno": {}}`（yt-dlp 默认只用 deno）。
- 元数据：`extract_info(url, download=False)`；格式选择 `bv*[height<=720]+ba/b[height<=720]/b`，合并为 mp4。
- 字幕：`writesubtitles=True`、`writeautomaticsub=False`、`subtitleslangs=["zh-Hans","zh-Hant","zh","zh-CN","en","en-US","en-GB"]`、`subtitlesformat="vtt"`。MVP 不用自动字幕（YouTube 自动字幕常带多语种机器翻译，语言选择复杂，且有逐词滚动重复）。
- 进度：`progress_hooks` 换算百分比；取消时在 hook 中抛出内部异常中断下载。
- 错误映射：对 `DownloadError` 的消息做关键字匹配（"Sign in"/"login" → LOGIN_REQUIRED；"Private" → PRIVATE_VIDEO；"not available in your country"/"geo" → GEO_RESTRICTED；"unavailable"/"removed"/"404" → VIDEO_UNAVAILABLE；"No video" → NO_VIDEO；其他 → DOWNLOAD_FAILED）。映射表放在 `ytdlp.py`，单元测试逐条覆盖。
- 可选 `VIDLENS_COOKIES_FROM_BROWSER`（如 `chrome`）传给 yt-dlp 的 `cookiesfrombrowser`，应对需要登录的视频。
- 白名单校验在交给 yt-dlp 之前完成（spec：不支持的网站不得发起请求），并设置 yt-dlp 的 `allowed_extractors` 为对应平台，防止重定向到通用提取器。
- 备选：自写各平台解析 —— 维护成本高；yt-dlp 已覆盖 YouTube/X/抖音/B 站。

### D4 转写：字幕优先 + faster-whisper
- 有人工字幕 → `subtitles.py` 解析 VTT（去标签、合并重复行、丢空段）。
- 否则 faster-whisper：`WhisperModel(VIDLENS_WHISPER_MODEL, device="auto", compute_type="int8")`，`vad_filter=True`，语言自动检测；模型实例在进程内懒加载并复用。分段迭代器每产出一段检查一次取消。
- 模型首次使用会自动下载（`small` 约 500MB），页面阶段说明里写明「首次运行需下载语音模型」。
- 备选：本机已有的 openai-whisper 命令行 —— 慢、需子进程解析输出；mlx-whisper —— 更快但只限 Apple Silicon，作为以后可选引擎。

### D5 关键帧：ffmpeg 场景检测 + 感知哈希
1. `ffmpeg -i v.mp4 -vf "select='gt(scene,0.3)',showinfo" -f null -` 解析 stderr 中的 `pts_time` 得到切换时间点；阈值 `VIDLENS_SCENE_THRESHOLD`（默认 0.3）。
2. 加入 `max(0.5, 时长×0.02)` 作为开头帧；候选不足 3 个时均匀采样补足。
3. 每个时间点 `ffmpeg -ss t -i v.mp4 -frames:v 1 -vf scale='min(1280,iw)':-2` 输出 JPEG。
4. `imagehash.phash` 按时间顺序去重，汉明距离 ≤ 6 视为重复（常量，可调）。
5. 超过上限时按时间均匀挑选；最终按时间排序编号 `F01…`。
- 选择逻辑（2、4、5）写成纯函数，可用合成数据单测；ffmpeg 部分用 `ffmpeg -f lavfi -i testsrc` 生成的短视频做集成测试。

### D6 分析：Claude 一次多模态请求 + 结构化输出
- SDK：`anthropic`（Python，2.x），零参数 `anthropic.Anthropic()`，自动读取 `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` / `ant auth login` 配置。
- 模型 `VIDLENS_MODEL`，默认 `claude-opus-5-5`；`output_config={"effort": VIDLENS_EFFORT}`，默认 `medium`（该模型默认值，显式写出）；不传 `thinking`（该模型自适应思考常开）。
- 调用 `client.beta.messages.parse(model, max_tokens=16000, betas=["server-side-fallback-2026-07-01"], fallbacks="default", output_format=VideoAnalysis, messages=[...])`。开启服务端拒答兜底：被安全分类器误拒时由 API 自动换模型重试。
- 内容顺序：说明文字 → 元数据 → 每张图前一行文字 `[F03 @ 01:23]` 再接 base64 JPEG 图片块 → 带时间戳转写（`[01:23] 文本`）→ 输出要求。系统提示说明两种类型的判定标准和按类型填写的字段。
- 先检查 `stop_reason`：`refusal` → ANALYSIS_REFUSED；`max_tokens` 或 `parsed_output is None` → ANALYSIS_INCOMPLETE。SDK 异常按类映射：`AuthenticationError`/`PermissionDeniedError` 及构造客户端时缺凭据 → LLM_NOT_CONFIGURED；其他 `APIStatusError` → LLM_ERROR（附 status 与 request_id）；`APIConnectionError` → LLM_ERROR。
- 结构化输出模型 `VideoAnalysis`（`analysis_schema.py`）：顶层 `video_type`、`confidence`、`type_reason`、`recommendation`、`recommendation_reason`、`summary`，以及 `project: ProjectAnalysis | None`、`content: ContentAnalysis | None`。数值范围约束不放进 schema（结构化输出不保证支持），由 `analyzer.py` 后处理：截断置信度、移除不存在的帧引用、按类型补齐缺失的分支为空结构。
- 分析器通过构造参数注入客户端，测试用假客户端返回固定 `parsed_output`。
- 健康检查判断凭据：存在 `ANTHROPIC_API_KEY`/`ANTHROPIC_AUTH_TOKEN` 环境变量或 `~/.config/anthropic/` 下有配置即视为「已配置」（不发请求、不花钱）。
- 备选：分两次请求（先分类再按类型分析）—— 多一次图片输入成本；一次请求结构化输出足够。

### D7 存储：本地目录 + JSON
- 数据目录 `VIDLENS_DATA_DIR`（默认 `./data`，加入 .gitignore）。每个任务 `data/jobs/<job_id>/`：`job.json`、`video.mp4`、`subs/*.vtt`、`transcript.json`、`frames/F01.jpg…`、`analysis.json`、`report/report.md`、`report/images/`。
- `job_id`：`YYYYMMDD-HHMMSS-<6位随机>`，可读且按时间排序。
- `job.json` 写入用「写临时文件 + `os.replace`」保证原子性；`JobStore` 内部加锁。
- 中间产物落盘使重试可以跳过已完成阶段：重试时若 `transcript.json`/`frames/`/`video.mp4` 已存在就复用（分析和渲染总是重跑）。
- 启动时扫描所有 `running`/`queued` 任务：`running` 改为 `failed/INTERRUPTED`，`queued` 重新入队。

### D8 API 契约

所有路径前缀 `/api`。错误统一 `{"error": {"code": "<ErrorCode>", "message": "<中文说明>"}}`。

| 方法 | 路径 | 请求 | 成功响应 | 错误 |
| --- | --- | --- | --- | --- |
| GET | `/health` | — | 200 `{"ffmpeg": bool, "llm_configured": bool, "model": str, "whisper_model": str}` | — |
| POST | `/jobs` | `{"input": str}` | 201 `Job` | 400 `INVALID_INPUT` / `UNSUPPORTED_URL` / `PLATFORM_NOT_SUPPORTED_YET` |
| GET | `/jobs` | — | 200 `{"jobs": [Job]}`（创建时间倒序，最多 50 条） | — |
| GET | `/jobs/{id}` | — | 200 `Job` | 404 `NOT_FOUND` |
| POST | `/jobs/{id}/cancel` | — | 200 `Job` | 404；409 `INVALID_STATE` |
| POST | `/jobs/{id}/retry` | — | 200 `Job` | 404；409 `INVALID_STATE` |
| GET | `/jobs/{id}/report` | — | 200 `{"markdown": str, "html": str}` | 404；409 `INVALID_STATE` |
| GET | `/jobs/{id}/report.zip` | — | 200 `application/zip` | 404；409 `INVALID_STATE` |
| GET | `/jobs/{id}/files/{path}` | — | 200 文件 | 404（不存在或越出任务目录） |

`Job` JSON：`id`、`input`、`url`、`platform`、`status`、`stage`、`progress`、`stage_message`、`error: {code, message} | null`、`meta: VideoMeta | null`、`stage_timings: {stage: {started_at, finished_at}}`、`created_at`、`updated_at`、`video_type`、`recommendation`（完成后填，用于列表展示）。

- 幂等性：创建不去重（spec：重复提交）；cancel 对 `cancelled` 状态返回 409；retry 只对 `failed`/`cancelled` 生效。
- 预览 HTML：`markdown-it-py` 关闭 `html` 选项，图片地址从 `images/F01.jpg` 改写为 `/api/jobs/{id}/files/report/images/F01.jpg`。
- 文件接口：`resolve()` 后校验位于任务目录内，且不允许访问 `video.mp4` 以外的隐藏文件。

### D9 前端：静态页面 + 轮询
- `index.html` + `app.js`（原生 ES 模块）+ `styles.css`，由 FastAPI `StaticFiles` 提供；不依赖 CDN（离线可用）。
- 任务未结束时每 1.5 秒轮询 `/api/jobs/{id}`，结束后拉取 `/report` 显示 HTML。
- 页面文案全部中文；错误码在前端映射为友好文案，未知错误码显示后端 message。

### D10 质量门禁
- `ruff check` + `ruff format --check`、`mypy src`（strict 对 `vidlens` 包）、`pytest`（默认排除 `network`、`slow` 标记）。
- `.github/workflows/ci.yml`：macOS/ubuntu 上 `uv sync` → 安装 ffmpeg → lint → mypy → pytest。当前无远程仓库，只能本地预检。

## Risks / Trade-offs

- [YouTube/X 反爬变化导致下载失败] → 依赖 `yt-dlp[default]` 并在 README 写明 `uv lock --upgrade-package yt-dlp`；提供 cookies 配置；错误信息保留原始摘要方便排查。
- [X 视频常需登录] → 返回 LOGIN_REQUIRED 并提示配置 `VIDLENS_COOKIES_FROM_BROWSER`。
- [whisper 首次下载模型慢 / 无网] → 阶段说明提示；模型名可配置为更小的 `base`。
- [20 张图 + 长转写的分析成本与延迟] → 时长上限 30 分钟、图片长边 1280、一次请求；`VIDLENS_EFFORT` 可调低。
- [结构化输出 schema 过于复杂导致拒绝或截断] → 字段扁平、列表元素简单；`max_tokens=16000`；截断时报 ANALYSIS_INCOMPLETE 可重试。
- [模型引用不存在的帧] → 后处理移除（spec：结果校验）。
- [单线程串行，长任务阻塞队列] → 个人自用可接受；取消可随时释放。
- [无 CI 运行环境] → 本地预检并在验证报告中如实标注。

## Migration Plan

全新项目，无迁移。启动：`uv sync` → `uv run vidlens` → 打开 `http://127.0.0.1:8765`。回滚：停止进程即可；数据目录独立，可直接删除。

## Open Questions

- whisper 默认 `small` 是否满足中文准确率 —— 实测后可调整默认值，不影响接口与任务拆分。
- 场景阈值 0.3 / 去重距离 6 是否合适 —— 实测后调参。

## 架构审查结论（阶段 ④，标准模式：Orchestrator 自审前三节）

**Change**：`add-video-analysis-mvp` **模式**：标准 **审查人**：Orchestrator · Claude Opus 5.5 **日期**：2026-12-18

### 1. API 契约

| 检查项 | 结果 | 说明 |
| --- | --- | --- |
| 每个端点有路径、方法、请求/响应结构、错误码表 | 通过 | D8 表格 |
| 错误码与现有体系一致 | 通过 | 全新体系，集中在 `errors.py` 单一枚举 |
| 分页、排序、过滤 | 通过 | MVP 只按创建时间倒序取 50 条；筛选留 V1 |
| 幂等性 | 通过 | D8 已定义重复创建、重复取消、重试的行为 |
| 契约文件先于实现 | 条件 | `models.py`/`analysis_schema.py`/`errors.py` 必须在 T1 先合入，其他任务只读 → tasks 1.x |
| 破坏性变更有版本 | 不适用 | 首版 |

### 2. 数据模型

| 检查项 | 结果 | 说明 |
| --- | --- | --- |
| 新数据有归属模块 | 通过 | `jobs/store.py` 独占 `job.json` 写入 |
| 索引 | 不适用 | 无数据库；列表扫描目录，量级为个人使用 |
| 迁移 up/down | 不适用 | 无数据库；`job.json` 带 `schema_version: 1` 便于以后升级 |
| 删除策略 | 通过 | 原视频完成后硬删；任务目录用户手动删 |

### 3. 安全

| 检查项 | 结果 | 说明 |
| --- | --- | --- |
| 鉴权 | 通过（有前提） | 单用户本机工具，只绑定 127.0.0.1，无鉴权；前提写入 README |
| 输入校验与输出编码 | 条件 | SSRF：白名单域名 + `allowed_extractors`；XSS：预览禁用 HTML、前端用 `textContent`；目录穿越：文件接口校验 → 各自对应 spec 场景，必须有测试 |
| 敏感数据 | 通过 | 不保存凭据；日志不打印请求体与 base64 图片 |
| 密钥不进仓库 | 通过 | 凭据只来自环境或 `ant` 配置；.gitignore 包含 `data/`、`.env` |
| 限流防重放 | 不适用 | 本机单用户 |
| 审计日志 | 不适用 | 任务 JSON 记录阶段时间即可 |

### 结论

- [x] 有条件通过，条件已转为任务：1.2（契约先行）、2.3 / 6.3 / 7.4（SSRF、XSS、目录穿越测试）。
