# 验证报告（阶段 ⑥）

**Change**：`add-audio-upload`  **模式**：标准  **分支**：`feat/add-audio-upload`（PR #20，合并为 `897bea5`）  **Verifier**：Orchestrator 本机门禁 + 浏览器验收；独立 Reviewer（sonnet，非 Implementer）  **日期**：2026-12-19

## 门禁结果

| 门禁 | 结果 | 证据 |
| --- | --- | --- |
| lint + 格式 | 通过 | `uv run ruff check .`：All checks passed；`ruff format --check`：150 files already formatted |
| 类型（mypy strict） | 通过 | no issues found in 37 source files |
| 单元 / 集成测试 | 通过 | `uv run pytest -q`：551 passed, 6 deselected（含用真实 ffmpeg 生成 mp4、mp3、带封面 mp3、纯音轨 mp4、伪装 mp3 的探测集成测试） |
| 前端语法 | 通过 | `node --check src/vidlens/web/static/app.js` |
| OpenSpec | 通过 | `openspec validate add-audio-upload --strict`：valid |
| CI | 通过 | PR #20 `9cb56a6`：`ci` 两次（push 50503061130 / pull_request 50503076578）均 `check (ubuntu-latest)`、`check (macos-latest)` success；`canary` 50503076574 ubuntu、macOS success |

## 浏览器验收（真实服务，独立端口 8766 与临时数据目录，验收后已停止并删除）

证据在 `evidence/`：

| 场景 | 结果 | 证据 |
| --- | --- | --- |
| 上传伪装成 mp3 的文本文件 | 被拒：「无法识别为视频或音频，请确认文件格式正确后重新上传」，不建任务 | `01-fake-mp3-rejected.png` |
| 上传带封面的 mp3（230 秒） | 按音频处理：`audio_only` 为真，`frames.json` 为 `[]`，没有截图目录；语音识别 12 段（中文）；各阶段耗时有记录；当前 Claude 组织被停用，按预期停在 `LLM_ERROR`。页面平台显示「本地文件（音频）」。截图中的申诉参考号与请求 ID 已遮盖 | `02-cover-mp3-reached-analysis.png` |

补充核对（curl 上传到同一临时实例）：

- 纯音调 mp3、静音 mp3：都在调用模型之前以 `TRANSCRIBE_FAILED`「音频里没有识别到语音，无法分析」失败。
- 按任务目录里的文件重建分析请求：开头是「请分析以下音频内容（纯音频，没有画面）…」，没有图片块。

## 审查

独立 Reviewer 两轴审查。Spec 轴：所有场景均已实现并有对应测试。Standards 轴：无 blocker；老 `meta.json` 兼容，`app.js` 用 `textContent`，没有新增错误码。结论「修改后通过」，2 条意见都已采纳：

1. `test_upload_unsupported_extension` 仍用 `meeting.mp3`。mp3 现在是支持的格式，这个测试已经测不到扩展名白名单。改为上传 `notes.txt`，并让探测结果返回「是视频」，确认扩展名检查在探测之前拒绝。
2. 「没有识别到语音」的说明与规范不一致：代码末尾多一个句号。已去掉句号，与规范一致，design 和测试同步修改。

修改后重跑全部门禁，结果如上表。

## 已知限制

1. 当前 Claude 组织被停用，音频任务未在真实环境跑完 AI 分析与报告生成。
2. 2 小时音频用 whisper `small` 转写约 20 分钟（实测约 6 倍速）。
3. 只按「有没有可见画面」区分音视频；只有音轨的 mp4 按音频处理。

## 结论

- [x] 本机门禁、浏览器验收、独立审查、CI 均通过，可进入 ⑦
