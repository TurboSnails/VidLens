# VidLens（视镜）

> 丢一个视频链接，还你一份带图的分析文档。

## 📌 简介

VidLens 是一个跨平台的视频内容分析工具。输入视频链接，自动提取画面与语音，
借助大模型完成内容理解、分类与总结，输出图文并茂的文档，
帮你快速判断视频的价值与用途。

## ✨ 核心功能

- 🔗 **多平台链接解析**：支持抖音、B 站、X、YouTube；微信视频号自动改用 B 站上的同款视频
- 🎙️ **语音转文字**：自动提取视频音频并转写为文本；也支持直接上传播客、会议录音等音频文件
- 🖼️ **关键帧截图**：智能识别场景切换，截取有代表性的画面
- 🧠 **内容分析与分类**：判断视频类型
  - **项目型**：产品演示、App 展示、技术实现等 → 输出功能拆解、页面结构、技术点
  - **内容型**：知识分享、观点、教程等 → 输出核心观点与要点汇总
- 📄 **图文文档生成**：一键导出 Markdown / PDF / Word，截图与文字对应排版
- ✅ **决策辅助**：给出"可作为新项目参考"或"仅作内容汇总"的建议，由你最终决定

## 🔄 工作流程

视频链接 → 解析下载 → 抽帧截图 + 语音转写 → AI 分析分类 → 生成图文文档 → 人工决策

## 🎯 适用场景

- 刷到好的 App / 产品演示，想快速拆解做竞品参考
- 收藏的知识类视频太多，想沉淀成可检索的文字笔记
- 为新项目做灵感调研、需求梳理

## 🛠️ 技术栈

- 客户端：本机网页（MVP）；后续 Flutter / Jetpack Compose
- 视频处理：yt-dlp、FFmpeg
- 语音识别：faster-whisper（本地）
- 内容分析：可选 Codex（本机 `codex` 命令行）、Gemini（google-genai SDK）、Claude（Anthropic Python SDK）多模态模型
- 文档输出：Markdown / PDF / DOCX

## 🚧 当前状态：MVP

已实现（本机网页版）：

- 支持 **YouTube、X（Twitter）、抖音、B 站** 链接或分享文案；小红书会提示「暂不支持」
- 支持**微信视频号**分享链接（`https://weixin.qq.com/sph/…`）：视频号的视频只能在微信里播放，无法下载，因此读取标题和作者后，自动在 B 站找同一作者的同款视频来分析；B 站没有同款时会说明原因，可改用上传
- B 站支持 `BV`/`av` 视频链接和 App 分享的 `b23.tv` 短链；多 P 视频分析链接里 `?p=` 指定的那一 P，没有指定时分析第 1 P；番剧、课程、直播不支持
- 支持**上传本地视频文件**（mp4、mov、m4v、mkv、webm、avi，默认最大 2 GB）：小红书、B 站没有同款的视频号等无法按链接处理的视频，先保存到本机再拖进网页即可
- 支持**上传音频文件**（mp3、m4a、wav、aac、flac、ogg、opus，默认最长 2 小时）：跳过截图，只根据转写内容分析；音频里识别不到语音时直接提示，不调用模型
- 有人工字幕时直接用字幕，否则用本地 faster-whisper 语音识别（中英文自动识别）
- ffmpeg 场景切换截图 + 感知哈希去重，默认最多 20 张
- 多模态分析：判定项目型 / 内容型（含置信度），按类型输出结构化内容和建议；分析模型可在网页上按任务选择 Codex、Gemini 或 Claude，失败后可换一个模型重试（不重新下载和转写）；已完成的任务也可以换模型**重新分析**，生成一份新文档，原文档保留，两份可互相跳转
- 生成图文 Markdown，网页预览，下载 zip（`report.md` + `images/`）
- 任务可取消、重试；分析中也能立即取消：Codex 进程随即结束；Claude、Gemini 已发出的请求无法撤回，仍会计费或计入免费额度，只是不再等待结果
- 已结束的任务可删除，会一并清掉它的文档、截图和保留的视频，不可恢复
- 服务只监听 `127.0.0.1`，数据只存本机

尚未实现：PDF / Word 导出、历史筛选与标记、手动增删截图（V1）；小红书的链接下载（V2，可先用本地上传）。各项能力的规范见 `openspec/specs/`，历次变更见 `openspec/changes/archive/`。

## 🚀 快速开始

前置条件：macOS 或 Linux，已安装 [uv](https://docs.astral.sh/uv/)、ffmpeg 4.0 及以上（含 ffprobe）、Node.js（yt-dlp 处理 YouTube 时需要 JS 运行时）。

```bash
# 1. 安装依赖
uv sync

# 2. 配置分析模型（至少一个，详见下方「分析模型」）
codex login                         # 默认：Codex，用 ChatGPT 账号登录
export GEMINI_API_KEY=…             # 可选：Gemini，Google AI Studio 的免费 key
ant auth login                      # 可选：Claude（或 export ANTHROPIC_API_KEY=sk-ant-…）

# 3. 启动
uv run vidlens                      # 打开 http://127.0.0.1:8765
```

首次处理没有字幕的视频时，会自动下载语音识别模型（`small` 约 500MB）。

### 常驻运行（macOS，推荐日常使用）

不想每次开终端？把 VidLens 装成登录后自动运行的服务，崩溃会自动重启：

```bash
scripts/service/install-service.sh install     # 安装并启动，之后一直在 http://127.0.0.1:8765
scripts/service/install-service.sh status      # 运行状态 + 健康检查（含凭据是否已配置）
scripts/service/install-service.sh restart     # 重启，同时更新到最新 main
scripts/service/install-service.sh logs [-f]   # 查看日志
scripts/service/install-service.sh uninstall   # 卸载
```

- 服务在单独的 main 克隆里运行（`~/Library/Application Support/vidlens/app`），每次启动先更新到最新 origin/main；断网时用现有代码照常启动。不碰你的工作目录和分支。
- 任务数据在 `~/Library/Application Support/vidlens/data`，与代码分开，更新不会丢历史任务。
- 凭据：Codex 执行 `codex login`、Claude 执行 `ant auth login` 即可（服务直接读取登录信息，不用重启）。Gemini key、`ANTHROPIC_API_KEY` 写进 `~/Library/Application Support/vidlens/env`（仅本人可读，安装时生成模板），然后 `restart`。下方「配置」表中的 `VIDLENS_*` 设置也写在这个文件里。

### 在手机和其他电脑上使用（经 Tailscale）

在已安装常驻服务的前提下，用 [Tailscale](https://tailscale.com) 把 VidLens 安全地开放给你自己的其他设备。不开放到公网，也只允许你本人的 Tailscale 账号访问：

1. 在这台 Mac 上安装 Tailscale（官网的 Standalone 版或 App Store 版），批准系统扩展并登录；在 Tailscale 设置里打开「CLI integration」。
2. 在手机（或另一台电脑）上安装 Tailscale，用**同一个账号**登录。
3. 在 Tailscale 管理后台的 DNS 页面启用 **HTTPS Certificates**。
4. 在仓库目录执行：

```bash
scripts/service/remote-access.sh on       # 开启：配置 Tailscale Serve 并重启服务，打印手机上要打开的网址
scripts/service/remote-access.sh status   # 查看远程访问状态
scripts/service/remote-access.sh off      # 关闭
```

5. 在手机浏览器打开打印出的 `https://<这台 Mac>.<tailnet>.ts.net`，可以提交链接、上传相册里的视频、查看和下载报告。

须知：

- `on` / `off` 会重启服务，**正在运行的任务会被中断**（脚本会先提示确认）。
- 只有允许名单中的账号能访问：`on` 会把当前登录的 Tailscale 账号写进配置文件的 `VIDLENS_REMOTE_USERS`。别人的账号、被分享设备、打了 tag 的设备、公网（Funnel）访问都会被拒绝。
- 身份按**设备**生效：你本人账号下的任何设备都能访问。手机丢失时，在 Tailscale 管理后台移除该设备。更稳妥的做法是在 Tailscale ACL 中只允许你本人访问这台 Mac 的 443 端口。
- 开启后，服务运行期间 Mac **接电源时不会睡眠**（屏幕照常熄灭）；用电池时照常睡眠，合上盖子也会睡眠，这时手机连不上。
- 本机访问 `http://127.0.0.1:8765` 不受影响；本机网页顶部会显示远程访问状态。
- 打不开时：先在 Mac 上执行 `remote-access.sh status`，确认 Tailscale 已连接、域名与配置一致；查看 `install-service.sh logs` 中的「远程访问拒绝」记录（会写明原因，如 `not_allowed` 表示账号不在允许名单）。
- 卸载服务前先执行 `remote-access.sh off`。

## 🤖 分析模型

网页「开始分析」旁的下拉框可以给每个任务选择分析模型，选择会被记住；任务失败后，可以在「重试」旁换一个模型再试，已完成的下载、转写和截图不会重做。三种模型使用相同的提示词和结果结构。

| 模型 | 准备 | 说明 |
| --- | --- | --- |
| **Codex**（默认） | 安装 Codex CLI，执行 `codex login` 用 ChatGPT 账号登录 | VidLens 调用本机 `codex exec`，额度和速度取决于你的 ChatGPT 套餐。Codex 以只读沙箱、空的临时目录运行，不保存会话、不加载你的 Codex 配置 |
| **Gemini** | 在 [Google AI Studio](https://aistudio.google.com) 创建免费 API key，在 env 文件写入 `GEMINI_API_KEY=…` 后 `restart` | 默认模型 `gemini-3.8-flash`；免费档有每分钟、每天的调用次数上限 |
| **Claude** | `ant auth login`，或设置 `ANTHROPIC_API_KEY` | 默认模型 `claude-opus-5-5` |

隐私：Gemini 免费档发送的内容（转写文本和截图）会被 Google 用于改进产品；Codex 走你的 ChatGPT 账号，是否用于训练取决于 ChatGPT「设置 → 数据控制」；Claude 按 Anthropic API 条款处理。不想让某段内容被用于训练时，换用对应的模型或调整账号设置。

key 只写在本机 env 文件中，不要提交到仓库，也不要贴到聊天或网页里。

## ⚙️ 配置（环境变量，均可选）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `VIDLENS_DATA_DIR` | `./data` | 任务、截图、文档的存放目录 |
| `VIDLENS_PORT` | `8765` | 端口（只监听 127.0.0.1） |
| `VIDLENS_LLM_PROVIDER` | `codex` | 默认分析模型：`codex` / `gemini` / `claude`（网页上可按任务改） |
| `VIDLENS_CODEX_BIN` | 从 PATH 查找 | `codex` 命令的完整路径（服务找不到 codex 时设置） |
| `VIDLENS_CODEX_MODEL` | Codex 默认 | Codex 使用的模型 |
| `VIDLENS_CODEX_EFFORT` | `medium` | Codex 推理强度 |
| `VIDLENS_CODEX_TIMEOUT` | `900` | 单次 Codex 分析的超时（秒） |
| `VIDLENS_GEMINI_MODEL` | `gemini-3.8-flash` | Gemini 模型 |
| `VIDLENS_MODEL` | `claude-opus-5-5` | Claude 模型 |
| `VIDLENS_EFFORT` | `medium` | Claude 推理强度：`low` / `medium` / `high` |
| `VIDLENS_WHISPER_MODEL` | `small` | faster-whisper 模型：`tiny` / `base` / `small` / `medium` … |
| `VIDLENS_MAX_DURATION` | `1800` | 视频时长上限（秒） |
| `VIDLENS_MAX_AUDIO_DURATION` | `7200` | 上传音频的时长上限（秒）；2 小时音频的转写在 Apple Silicon 上约需 20 分钟 |
| `VIDLENS_MAX_FRAMES` | `20` | 截图数量上限 |
| `VIDLENS_SCENE_THRESHOLD` | `0.3` | 场景切换灵敏度（越小截图越多） |
| `VIDLENS_KEEP_VIDEO` | 关闭 | 设为 `1` 时处理完保留原视频 |
| `VIDLENS_COOKIES_FROM_BROWSER` | 无 | 如 `chrome`：使用浏览器登录状态下载需要登录的视频 |
| `VIDLENS_MAX_UPLOAD_MB` | `2048` | 上传视频或音频文件的大小上限（MB） |
| `VIDLENS_REMOTE_USERS` | 无 | 远程访问允许的 Tailscale 账号，逗号分隔（由 `remote-access.sh on` 写入；为空时不开启远程访问） |
| `VIDLENS_REMOTE_HOST` | 无 | 这台 Mac 的 Tailscale HTTPS 域名（由 `remote-access.sh on` 写入） |
| `VIDLENS_REMOTE_PORT` | `8775` | 供 Tailscale Serve 转发的本机端口（只监听 127.0.0.1） |

## ❓ 常见问题

- **提示「YouTube 触发了人机验证」**：YouTube 对本机 IP 做了反爬限制，稍后重试；若频繁出现，设置 `VIDLENS_COOKIES_FROM_BROWSER=chrome`。
- **X 视频提示需要登录**：同上，使用浏览器 cookies。
- **下载突然全部失败**：平台更新了反爬策略，升级 yt-dlp：`uv lock --upgrade-package yt-dlp && uv sync`。
- **视频号视频怎么分析**：在微信里复制视频的分享链接（`https://weixin.qq.com/sph/…`）粘贴到网页，会自动找 B 站同款。提示没找到时，说明作者没有用同样的名字和标题发到 B 站，请改用上传。
- **没有同款的视频号 / 小红书视频怎么分析**：在手机或电脑上把视频保存为文件（或录屏），拖到网页的上传区域。上传的是副本，任务完成后自动删除（设置 `VIDLENS_KEEP_VIDEO=1` 可保留），原文件不受影响。
- **分析阶段提示未配置凭据**：按错误说明配置对应模型（Codex：`codex login`；Gemini：env 文件写入 `GEMINI_API_KEY` 后 `restart`；Claude：`ant auth login` 或 `ANTHROPIC_API_KEY`），然后在网页上点「重试」；也可以在重试旁换一个已配置的模型。
- **Gemini 提示免费额度或频率已达上限**：稍后再试，或换 Codex / Claude 重试。
- **启动时提示数据目录正在被另一个 VidLens 使用**：已有一个服务在运行（如常驻服务），直接打开它的网页即可；确实要同时运行两个时，用 `VIDLENS_DATA_DIR` 和 `VIDLENS_PORT` 给第二个指定另外的目录与端口。

## 🧑‍💻 开发

开发流程与规范见 `AGENTS.md`。常用命令：

```bash
uv run ruff check . && uv run ruff format --check .   # lint 与格式
uv run mypy src                                        # 类型检查（strict）
uv run pytest                                          # 单元 + 集成测试（默认跳过 network、slow）
uv run pytest -m slow                                  # 需要下载 whisper 模型的测试
uv run pytest -m "network or slow" tests/canary -rs    # 真实平台巡检（联网）
```

**定时巡检与依赖升级**：GitHub Actions 每周一用真实 YouTube / X 视频跑一遍 下载 → 转写 → 抽帧（`.github/workflows/canary.yml`，也可在 Actions 页手动运行）。定时巡检失败会自动开 issue，恢复后自动关闭。Dependabot 每天检查 yt-dlp 新版并开升级 PR，PR 上会跑同一套巡检，通过后再合并。

GitHub 的服务器 IP 几乎总会被 YouTube 人机验证拦下，所以 CI 巡检里 YouTube 用例通常是“跳过”。要真正覆盖 YouTube，可在自己的 Mac 上安装本机巡检（每周一 10:30，在单独的 main 克隆里运行，不碰你的工作目录；失败时发系统通知并开 GitHub issue）：

```bash
scripts/canary/install-local-canary.sh install     # 安装（需已登录 gh）
scripts/canary/install-local-canary.sh run         # 立即跑一次
scripts/canary/install-local-canary.sh status      # 查看上次结果
scripts/canary/install-local-canary.sh uninstall   # 卸载
```
