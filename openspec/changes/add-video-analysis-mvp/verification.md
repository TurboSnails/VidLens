# 验证报告（阶段 ⑥）

> 本仓库暂无 CI 远端（`.github/workflows/ci.yml` 已就绪，未推送），以下全部为本机**预检**结果，推送后以 CI 为准。

**Change**：`add-video-analysis-mvp`  **模式**：标准  **分支/提交**：`feat/add-video-analysis-mvp`（复审修复提交，基于 `37abcf6`）  **Verifier**：Orchestrator（命令输出）+ 独立 Reviewer（opus，非 Implementer）  **日期**：2026-12-18

## 门禁结果

| 门禁 | 结果 | 证据（命令 + 输出摘要） |
| --- | --- | --- |
| lint + 格式 | 通过（预检） | `uv run ruff check .` → All checks passed!；`uv run ruff format --check .` → 80 files already formatted |
| 类型检查 | 通过（预检） | `uv run mypy`（strict + pydantic 插件）→ Success: no issues found in 31 source files |
| 单元 / 集成测试 | 通过（预检） | `uv run pytest -q` → 302 passed, 2 deselected（连续 3 次稳定） |
| 联网 / 慢测试 | 通过（预检） | `uv run pytest -q -m 'network or slow'` → 2 passed（真实 YouTube 解析 + 真实 faster-whisper 解码） |
| 前端语法 | 通过（预检） | `node --check src/vidlens/web/static/app.js` 无输出 |
| 规范校验 | 通过 | `openspec validate add-video-analysis-mvp --strict` → Change is valid |
| E2E / 浏览器验收 | 通过（分析阶段用演示桩） | 见下文“端到端”与“人工验收” |
| 契约检查 | 通过 | `tests/test_contracts.py`、`tests/test_wiring.py`：各阶段实现满足 `stages.py` Protocol，默认装配为真实实现 |
| 安全检查 | 通过（人工） | 仅绑 127.0.0.1；TrustedHost + Origin 校验（跨源 POST → 403 FORBIDDEN）；文件接口在 resolve 之后限定 `frames/`、`report/`，`..%2Fjob.json`、`frames%2F..%2Fjob.json`、`report%2F..%2Fmedia.json` 均 → 统一 404（真实服务实测）；预览禁 HTML、屏蔽外部图片，`<script>` 以文本显示 |
| 迁移演练 / 性能基线 / 覆盖率 | 不适用 | 无数据库；MVP 无性能基线；未接覆盖率统计 |

## 端到端（task 9.2）

真实服务 `uv run vidlens`（127.0.0.1:8765），视频 “Me at the zoo”（https://youtu.be/jNQXAC9IVRw，19 秒）：

| 阶段 | 结果 | 耗时 |
| --- | --- | --- |
| 解析（yt-dlp 元数据） | 成功 | 5.06 s |
| 下载 | 成功 | 4.63 s |
| 转写 | 成功，来源：平台字幕 en，6 段 | 0.54 s（与抽帧并行） |
| 抽帧 | 成功，3 帧（0.5 / 6.33 / 12.67 s，320×240 不放大） | 0.54 s |
| AI 分析 | **未在真实模型上运行**：本机无 Claude 凭据，按设计返回 `LLM_NOT_CONFIGURED` 并给出中文配置提示；重试复用已有产物，各阶段均有 `finished_at` | — |

- 无字幕路径：用真实 faster-whisper small（int8，VAD）对音频转写成功（4 段，4.8 s）。期间发现并修复 PyAV 19 与 faster-whisper 1.2.1 不兼容（`av>=15,<19`，附回归测试 `tests/test_dependencies.py`）。
- 完整报告链路用**演示桩分析器**（返回固定的【演示用假分析】结果）在独立实例（端口 8766）上跑通：真实解析、下载、转写、抽帧，加上桩分析结果，再经真实渲染与导出。zip 内含 `report.md` 与 `images/F01–F03`，引用全部可解析；`keep_video=false` 时视频文件已删除。
- 用户配置凭据后的真实分析：见 README“快速开始”（`ant auth login` 或设置 `ANTHROPIC_API_KEY`），之后在任务详情点“重试”即可从分析阶段继续。

## /opsx:verify 结果

- 实现与 specs 的差异：Host 头伪造时返回 Starlette 自带的纯文本 400 “Invalid host header”，不是统一错误 JSON（spec 要求的是拒绝，已满足；格式差异记为已知小问题）。
- 未实现的场景：无（真实模型分析的场景有 MockTransport 单测覆盖，真实调用待用户凭据）。
- 超出 specs 的改动：无。

## 跳过的测试

| 用例 | 原因 | 何时恢复 |
| --- | --- | --- |
| `network`、`slow` 标记的 2 个用例 | 默认 addopts 排除，避免 CI 依赖外网 | 已手动运行并通过；CI 可加单独的可选 job |

## 人工验收（task 9.3）

| 路径 | 结果 | 证据 |
| --- | --- | --- |
| 提交合法 YouTube 分享文案 → 看到阶段进度 | 通过 | `evidence/01-progress.png` |
| 提交抖音链接（含 www 子域）→ 中文提示“暂不支持抖音，后续版本将陆续支持更多平台。” | 通过 | `evidence/03-reject-douyin.png` |
| 完成任务 → 预览报告（头部列表、图文对应、时间戳跳转 `&t=`、其他截图、附录逐行）→ 下载 zip | 通过（分析内容为演示桩） | `evidence/02-report-preview.png`（修复前）、`evidence/04-report-preview-fixed.png`（排版修复后） |
| 未配置凭据 → 顶部环境提示 | 通过 | 同上截图顶部横幅 |

## 独立审查（task 9.4）

- 第一轮：Reviewer（opus，非 Implementer）按 Standards / Spec 两轴审查，提出约 20 项问题，各泳道第二轮全部修复（见提交 `bffb7ae`…`37abcf6`）。
- 复审（第二轮修复）：结论“有条件通过”。上一轮 19 条中 15 条已修复、4 条部分修复；新发现 4 条，处理如下：
  - N1（应修复）：`frames/../job.json` 可绕过文件接口的前缀检查 → 改为 resolve 后再校验所在目录，补 3 个参数化测试；真实服务实测返回 404。
  - N2（次要）：全局错误处理返回的错误码不在枚举内、说明为英文 → 改为枚举内错误码 + 中文说明，补测试。
  - N3（次要）：`stop()` 先取消后置标记，且会把用户主动取消改写成 INTERRUPTED → 调整顺序并单独记录用户取消，补 2 个测试。
  - 第 6 条剩余（并行阶段等待顺序）：改用 `wait(FIRST_EXCEPTION)` 立即联动取消；同时修复联动取消产生的 JobCancelled 掩盖真实错误的问题，补测试。
  - N4（次要）：降级提示改为区分“超时 / 失败”，补测试；降级时保留 max_frames 张为第一轮 issue 3 的既定行为，未改，列入已知小问题。
- 第三轮复审（修复确认）：**通过**。N1–N4 与第 6 条全部确认修复，无新问题；Reviewer 额外实测了指向 `job.json` 的符号链接、`framesX/` 前缀碰撞、`frames` 目录本身，均返回统一 404。

## 已知小问题 / 后续

1. 伪造 Host 返回纯文本 400，不是统一 JSON（不影响安全）。
5. 场景检测降级时均匀截取 max_frames 张，画面变化少的视频会出现相似截图（去重被保底数量覆盖）。
6. 详情面板快速切换任务时，`refreshDetail` 最多 1.5 秒内可能显示上一个任务的内容（审查第 15 条遗留）。
2. YouTube 会间歇触发“确认你不是机器人”，已给出专门提示；可配置 `VIDLENS_COOKIES_FROM_BROWSER` 缓解。
3. Apple Silicon 上 faster-whisper 只走 CPU，长视频转写较慢；后续可评估 MPS / whisper.cpp。
4. 真实 Claude 分析需用户配置凭据后补跑一次，并把结果补到本报告。

## 结论

- [x] 全部通过（本机预检），可进入 ⑦
- [ ] 失败，回到 ⑤
- [x] 需用户决定：本机预检与浏览器验收全部通过；真实模型分析需用户提供凭据后补跑；归档（`/opsx:archive`）待用户确认
