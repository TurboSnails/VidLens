# AGENTS.md

## 项目一句话
VidLens（视镜）：本机运行的视频分析工具。粘贴 YouTube、X、抖音、B 站链接，或上传本地视频 / 音频，自动下载、转写、截关键帧，用多模态模型（Codex / Gemini / Claude）分析分类，生成图文 Markdown 文档。当前阶段：MVP，个人自用。

## 工作流
本项目使用 fullstack-workflow：OpenSpec 为唯一 Spec 来源（`openspec/`），实现用 TDD，门禁以 GitHub Actions 的 `ci` 为准，推送前先在本地预检。开始任何任务前先运行 `/fullstack-workflow` 判定模式。

## 目录与归属
| 目录 | 负责的层 | 说明 |
| --- | --- | --- |
| `src/vidlens/{config,errors,models,analysis_schema,stages}.py` | 契约（单一 owner：Orchestrator） | 其他任务只读；需改动时回报 |
| `src/vidlens/sources/` | 链接解析与下载（yt-dlp） | 平台解析器插件式注册 |
| `src/vidlens/media/` | 转写（字幕 / faster-whisper）、关键帧（ffmpeg） | |
| `src/vidlens/analysis/` | 多模态分析（Codex / Gemini / Claude） | |
| `src/vidlens/report/` | Markdown 文档、zip、HTML 预览 | |
| `src/vidlens/jobs/` | 任务存储、流水线编排、队列 | |
| `src/vidlens/api/` | FastAPI 路由 | 只监听 127.0.0.1 |
| `src/vidlens/web/static/` | 网页（原生 HTML/JS/CSS，无构建） | |
| `tests/` | 与源码目录一一对应 | |

## 门禁命令
```bash
uv run ruff check .            # lint
uv run ruff format --check .   # 格式
uv run mypy src                # 类型检查（strict）
uv run pytest                  # 单元 + 集成（默认跳过 network、slow）
uv run pytest -m slow          # 需下载 whisper 模型
uv run pytest -m network       # 需外网（与 Claude 凭据）
node --check src/vidlens/web/static/app.js
```

## 编码规范
- Python 3.12，类型标注完整，mypy strict 通过。
- 对用户可见的失败一律抛 `VidLensError(ErrorCode.X, "中文说明")`；不要新造错误码，需要时回报 Orchestrator 修改 `errors.py`。
- 外部依赖（yt-dlp、faster-whisper、ffmpeg、Codex CLI、google-genai、Anthropic SDK）都包在适配层后面，通过构造参数注入，单元测试用假实现，不触网、不下载模型。
- 长操作在可中断点调用 `CancelToken.raise_if_cancelled()`，进度通过 `ProgressCallback(fraction, message)` 上报。
- 用户可见文案用中文；代码标识符用英文。
- 日志不打印凭据、请求体或 base64 图片。
- 网页插入任何用户或模型产生的文本用 `textContent`，不拼 HTML。

## 禁止事项
- 不直接修改 `openspec/specs/`，只通过 change 归档同步。
- 不提交密钥、`.env`、`data/`。
- 不把白名单之外的 URL 交给下载器。

## 多 Agent
Reviewer 与 Implementer 不同；并行任务各用 worktree；契约文件串行，只由 Orchestrator 修改。
