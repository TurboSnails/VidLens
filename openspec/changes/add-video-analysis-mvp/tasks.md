> 排序说明：按「契约先行，再并行」组织。第 1 组产出所有模块共享的类型与接口（契约文件单一 owner），之后 A/B/C/D 四条泳道按文件不相交并行，最后第 9 组用真实链接打通端到端（tracer bullet 的真实验证）。每条任务写明 层 · 文件 · 验收 · 依赖。泳道内串行，泳道间文件集不相交。
>
> 通用验收命令：`uv run ruff check . && uv run ruff format --check . && uv run mypy src && uv run pytest`

## 1. 脚手架与契约（Orchestrator，owner：契约文件）

- [x] 1.1 [infra] 建立 `pyproject.toml`（uv、Python 3.12、依赖与开发依赖、`vidlens` 命令入口、ruff/mypy/pytest 配置与 `network`/`slow` 标记）、`.gitignore`、`src/vidlens/__init__.py`、`__main__.py`；验收：`uv sync` 成功，`uv run vidlens --help` 输出用法。依赖：无
- [x] 1.2 [infra] 写契约文件 `config.py`（Settings，环境变量与默认值）、`errors.py`（ErrorCode 枚举、VidLensError）、`models.py`（Platform、VideoMeta、TranscriptSegment、Transcript、Frame、JobStatus、JobStage、Job、CancelToken、ProgressCallback）、`analysis_schema.py`（VideoAnalysis 及子模型）；验收：`tests/test_contracts.py` 覆盖 Settings 默认值、Job JSON 往返序列化，mypy 通过。依赖：1.1
- [x] 1.3 [infra] 写 `AGENTS.md`、`CLAUDE.md`、`.github/workflows/ci.yml`，补充 `openspec/config.yaml` 的 context 与 rules；验收：文件存在，CI 配置中的命令与本地验收命令一致。依赖：1.1

## 2. 链接解析与视频获取（泳道 A，文件：`src/vidlens/sources/**`、`tests/sources/**`）

- [x] 2.1 [api] `sources/url.py`：从文本提取 URL、平台识别、白名单、已知未支持平台；`youtube.py`/`x.py`：域名、链接规范化、时间戳链接；`base.py`：解析器协议与注册表；验收：`tests/sources/test_url.py` 覆盖 link-resolution 的「分享文案中包含链接」「输入不含链接」「受支持平台」「已知但未支持的平台」「不支持的网站」。依赖：1.2
- [x] 2.2 [api] `sources/ytdlp.py`：元数据解析（含时长上限检查）、下载（720p 内、人工字幕、进度回调、取消、清理不完整文件）、错误映射；验收：`tests/sources/test_ytdlp.py` 用假 `YoutubeDL` 覆盖「元数据解析成功」「私密视频」「无法归类的错误」「超出时长上限」「带人工字幕的视频」「进度更新」「下载中取消」，错误映射表逐条测试。依赖：2.1
- [x] 2.3 [api] 安全：白名单外 URL 不得触发 yt-dlp；验收：测试断言对 `example.com` 与 `127.0.0.1` 输入时假 `YoutubeDL` 未被构造，且 `allowed_extractors` 被设置。依赖：2.2

## 3. 转写（泳道 B，文件：`src/vidlens/media/subtitles.py`、`media/transcribe.py`、`tests/media/test_subtitles.py`、`tests/media/test_transcribe.py`）

- [x] 3.1 [api] `media/subtitles.py`：WebVTT 解析、去标签、合并重复、丢空段；验收：`tests/media/test_subtitles.py` 用 fixtures 覆盖「使用字幕」「字幕清理」。依赖：1.2
- [x] 3.2 [api] `media/transcribe.py`：字幕优先选择、faster-whisper 适配（懒加载、VAD、语言检测、逐段取消）；验收：单元测试用假模型覆盖「无字幕视频」「无语音」「识别中取消」；`slow` 标记的集成测试用真实小模型转写 ffmpeg 合成的静音音频返回空列表。依赖：3.1

## 4. 关键帧（泳道 B，文件：`src/vidlens/media/keyframes.py`、`media/ffmpeg.py`、`tests/media/test_keyframes.py`、`tests/media/test_ffmpeg.py`）

- [x] 4.1 [api] 选择逻辑纯函数：开头帧、不足补足、感知哈希去重、上限均匀挑选、编号；验收：`tests/media/test_keyframes.py` 覆盖「静态画面视频」「相同画面多次出现」「候选超过上限」。依赖：1.2
- [x] 4.2 [api] `media/ffmpeg.py` 与抽帧流程：场景检测解析、按时间点截图、缩放到长边 ≤1280、ffprobe 取时长与是否有音轨；验收：集成测试用 `ffmpeg -f lavfi` 生成含 3 个色块场景的 9 秒视频，得到 ≥3 张、长边 ≤1280、编号递增的截图（「多场景视频」）。依赖：4.1

## 5. AI 分析（泳道 C，文件：`src/vidlens/analysis/**`、`tests/analysis/**`）

- [x] 5.1 [api] `analysis/prompt.py`：系统提示与多模态内容构造（元数据、`[F03 @ 01:23]` 标注 + 图片、带时间戳转写、无语音说明）；验收：`tests/analysis/test_prompt.py` 覆盖「构造分析请求」（图片数、标注、转写文本）。依赖：1.2
- [x] 5.2 [api] `analysis/analyzer.py`：Claude 调用（`beta.messages.parse` + 结构化输出 + 服务端拒答兜底）、stop_reason 处理、异常映射、结果后处理（置信度截断、移除不存在帧引用、按类型补齐）；验收：`tests/analysis/test_analyzer.py` 用假客户端覆盖「产品演示视频」「内容型结果」「给出建议」「引用不存在的截图」「未配置凭据」「模型拒答」、截断与 API 错误。依赖：5.1

## 6. 文档生成（泳道 C，文件：`src/vidlens/report/**`、`tests/report/**`）

- [x] 6.1 [api] `report/markdown.py`：固定头部、项目型/内容型正文、图文对应与「其他截图」、时间戳链接、转写附录；验收：`tests/report/test_markdown.py` 覆盖「头部内容」「内容型文档结构」「截图紧跟要点」「YouTube 时间戳」「附录」。依赖：1.2
- [x] 6.2 [api] `report/export.py`：写出 `report/report.md` + `report/images/`、zip 打包、安全 HTML 预览（禁用原始 HTML、改写图片地址）；验收：测试覆盖「下载 zip」（解压后图片齐全）。依赖：6.1
- [x] 6.3 [api] 安全：预览防注入；验收：测试覆盖「预览防注入」（`<script>` 被转义）。依赖：6.2

## 7. 任务编排与 API（泳道 D，文件：`src/vidlens/jobs/**`、`src/vidlens/api/**`、`tests/jobs/**`、`tests/api/**`）

- [x] 7.1 [api] `jobs/store.py`：任务目录、原子写 `job.json`、列表倒序、加锁；验收：`tests/jobs/test_store.py` 覆盖读写往返、并发写不损坏、列表排序。依赖：1.2
- [x] 7.2 [api] `jobs/pipeline.py`：按阶段编排（解析 → 下载 → 转写 ∥ 抽帧 → 分析 → 渲染），阶段计时、进度映射、取消检查、复用已有中间产物、完成后清理视频；各阶段通过可注入的接口调用（测试用假实现）；验收：`tests/jobs/test_pipeline.py` 覆盖「成功完成」「完成后删除原视频」「重试复用已下载视频」、阶段失败传递错误码。依赖：7.1
- [x] 7.3 [api] `jobs/manager.py`：队列 + 单工作线程、取消（排队/运行中）、重试、启动恢复；验收：`tests/jobs/test_manager.py` 覆盖「重复提交」「取消排队中的任务」「重试失败任务」「服务重启」及非法状态 `INVALID_STATE`。依赖：7.2
- [x] 7.4 [api] `api/app.py`：D8 全部端点、统一错误格式、静态页面挂载、只绑定 127.0.0.1；验收：`tests/api/test_app.py` 用 TestClient + 假 manager 覆盖「创建任务」「获取文件防目录穿越」「未完成任务获取文档」、提交被拒的 400 错误码、健康检查字段。依赖：7.3

## 8. 网页界面（泳道 D，文件：`src/vidlens/web/static/**`）

- [x] 8.1 [web] `index.html`/`app.js`/`styles.css`：输入与提交、健康提示、最近任务列表、任务详情（阶段、进度条、错误、取消/重试）、文档预览与下载、轮询；错误码中文映射；所有用户/模型文本用 `textContent` 插入；验收：`node --check app.js` 通过；第 9 组浏览器验收覆盖「提交并查看进度」「提交被拒」。依赖：7.4

## 9. 集成与验证（Orchestrator + Verifier）

- [x] 9.1 [infra] 合入 A/B/C/D 泳道，把真实阶段实现接入 `jobs/pipeline.py` 的默认装配；验收：通用验收命令全绿。依赖：2.3、3.2、4.2、5.2、6.3、7.4、8.1
- [x] 9.2 [infra] 端到端（tracer bullet 真实验证）：启动服务，用一个公开 YouTube 链接跑到分析阶段之前全部成功（下载、转写、抽帧），记录各阶段耗时；有 Claude 凭据时跑完全流程并检查文档（本机无凭据，真实模型调用待用户配置后补跑，见 verification.md）；验收：`network` 标记测试或手工运行记录写入 verification.md。依赖：9.1
- [x] 9.3 [web] 浏览器验收：提交合法链接看到进度、提交抖音链接看到中文提示、完成任务预览与下载；验收：截图存入 `openspec/changes/add-video-analysis-mvp/evidence/`。依赖：9.2
- [x] 9.4 [infra] 独立审查（Reviewer ≠ Implementer）按 Standards 与 Spec 两轴审查全部改动，问题修复后复审；验证报告 `verification.md` 填写完毕；README 补充安装与使用说明。依赖：9.3
