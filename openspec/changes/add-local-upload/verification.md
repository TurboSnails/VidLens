# 验证报告（阶段 ⑥）

**Change**：`add-local-upload`  **模式**：标准  **分支**：`feat/local-upload`  **Verifier**：Orchestrator 本机门禁 + 浏览器验收；GitHub Actions（CI，PR 中）；独立 Reviewer（sonnet，非 Implementer）  **日期**：2026-12-18

## 门禁结果

| 门禁 | 结果 | 证据 |
| --- | --- | --- |
| lint + 格式 | 通过 | `uv run ruff check .`：All checks passed；`uv run ruff format --check .`：111 files already formatted |
| 类型（mypy strict） | 通过 | `uv run mypy src`：no issues found in 33 source files |
| 单元 / 集成测试 | 通过 | `uv run pytest -q`：368 passed, 4 deselected（network/slow 由巡检覆盖） |
| 前端语法 | 通过 | `node --check src/vidlens/web/static/app.js` |
| CI | 见 PR | `ci` 工作流 ubuntu + macOS |

## 浏览器验收（真实服务，`uv run vidlens`，独立数据目录）

证据在 `evidence/`：

| 场景 | 结果 | 证据 |
| --- | --- | --- |
| 上传 mp3 被拒（前端预检，未发请求、未建任务） | 通过 | `01-mp3-rejected.png` |
| 上传中显示进度、可取消；取消后 `.part` 被删除、无任务 | 通过 | `02-uploading-progress.png`、`03-upload-cancelled.png`；取消后 `data/uploads/`、`data/jobs/` 均为空 |
| 真实 20 秒视频（中文文件名含空格）上传 → 下载阶段跳过 → 语音识别 → 抽帧 → AI 分析 | 跑到 AI 分析；因本机无模型凭据失败于 LLM_NOT_CONFIGURED（预期） | `04-local-job-reached-analysis.png`；任务目录含 `upload/source.mp4`、`transcript.json`（ASR 识别出 "The elephant has a very long trunk."）、`frames/F01–F03.jpg`、`meta.json`（title「产品 演示」，duration 20.0） |
| 报告头部显示「来源文件」 | 通过（真实渲染器 + 真实任务文件，仅分析结果为替身） | `06-report-header.md`：平台「本地文件」、作者「（未知）」、来源文件「产品 演示.mp4」 |
| 绕过前端直接请求 | 通过 | curl：mp3 → 400 UNSUPPORTED_FILE；mp3 改名 .mp4 → 400「无法识别为视频」；跨站 Origin → 403；`X-Filename: ../../etc/passwd.mp4` → 显示名 `passwd.mp4`，数据目录外无文件 |

验收中发现既有 UI 问题：失败 / 取消的任务详情仍显示「正在分析…」等运行中提示（URL 任务同样存在）。已修复（`f3ae9f1`），修复后截图 `05-failed-job-detail-after-fix.png`。

## 实现偏差与处理

- 后端实现者把分块写盘放在 async 端点内同步执行，偏离 design D8。已改为攒 4 MB 后经线程池写盘，并补多批完整性（9 MB+）与客户端断开清理两个测试（`786aed2`）。

## 审查

独立 Reviewer 两轴审查（Spec / Standards）结论「修复后通过」，4 条发现全部采纳（`8bef86b`）：

1. 重要：`submit_upload` 建任务后移动文件失败会留下孤儿任务 → 失败时删除任务目录再抛出；`rename` 改 `shutil.move` 支持跨文件系统。
2. 重要：负数 `Content-Length` 使磁盘预检失效 → 视为未声明，按上限保守预检。
3. 建议：清洗后文件名无扩展名时提示语残缺 → 单独提示「文件名缺少扩展名」。
4. 建议：「本地文件时间戳为纯文本」场景无直接断言 → 补测试。

复审（同一 Reviewer，核对 `8bef86b`）：4 条均「已解决」，未引入新问题；另核查了失败回滚中 `rmtree` 与 `_recover` / 列表接口、`shutil.move` 成功后再失败时暂存文件的清理路径，均无问题。结论「通过」。

## 已知限制

1. 本机无模型凭据，本地上传任务未在真实环境跑完 AI 分析与报告生成；这两步与 URL 任务共用，已有单测覆盖，报告头部差异已用真实渲染器验证。
2. 回滚到旧版本后，旧版本无法读取 `platform=local` 的任务（design 回滚说明）。
3. 每次只能上传一个文件；不支持纯音频、批量与断点续传（proposal 非目标）。

## 结论

- [x] 本机门禁、浏览器验收、独立审查与复审均通过；CI 结果见 PR
