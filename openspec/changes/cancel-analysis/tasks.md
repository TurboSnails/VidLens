## 1. 契约与流水线（最窄端到端路径）

- [x] 1.1 契约 + 流水线取消分析
  - 层：契约、jobs。文件：`src/vidlens/stages.py`、`src/vidlens/jobs/pipeline.py`；所有分析器替身（`tests/jobs/conftest.py`、`tests/jobs/test_upload.py`、`tests/jobs/test_llm_providers.py`）。
  - 验收：新测试「分析中取消」——阻塞的替身分析器运行时取消，1 秒内任务为 `cancelled`，`analyzing` 有结束时间，没有 `analysis.json` / `report.md`，下一个排队任务开始并完成。
  - 依赖：无。
- [x] 1.2 放弃后返回、服务停止、取消后重试
  - 层：jobs。文件：`tests/jobs/test_cancel_analysis.py`。
  - 验收：被放弃的调用稍后返回结果或抛错，任务保持 `cancelled` 且无错误信息；分析中 `stop()` 得到 `INTERRUPTED`；取消后重试不再调用下载、转写、截帧，直接分析并完成。
  - 依赖：1.1。

## 2. 分析器

- [x] 2.1 Codex 可中断等待
  - 层：analysis。文件：`src/vidlens/analysis/codex.py`、`tests/analysis/test_codex.py`。
  - 验收：runner 收到取消令牌；取消时抛 `JobCancelled`（不是 `LLM_ERROR`）；`run_subprocess` 真实子进程测试中取消与超时都在 2 秒内结束子进程和孙进程；超时仍映射为 `LLM_ERROR`；长提示词（>1 MB）经标准输入完整传入。
  - 依赖：1.1。
- [x] 2.2 Claude / Gemini 接受取消参数
  - 层：analysis。文件：`src/vidlens/analysis/analyzer.py`、`gemini.py` 及对应测试。
  - 验收：令牌已取消时抛 `JobCancelled` 且客户端替身未被调用；未取消时行为不变。
  - 依赖：1.1。
- [x] 2.3 README 说明取消行为（Codex 立即结束；Claude / Gemini 已发出的请求照常计费）
  - 层：文档。文件：`README.md`。验收：人工检查。依赖：2.1、2.2。

## 3. 验收

- [x] 3.1 临时实例端到端：真实 Codex 分析中点「取消」（网页），记录从点击到 `cancelled` 的耗时，确认 `codex` 进程已不存在；再点「重试」完成为 `done`。
  - 依赖：2.1。
- [ ] 3.2 门禁：ruff、ruff format、mypy、pytest、`openspec validate --strict`；独立审查；CI 通过；写 `verification.md`。
  - 依赖：全部。
