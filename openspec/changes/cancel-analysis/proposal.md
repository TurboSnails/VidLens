模式：标准。理由：改动分析器契约（`stages.py` 的 `Analyzer.analyze` 增加取消参数），涉及任务流水线、Codex 子进程管理与线程生命周期三处，属于跨层改动；不涉及认证、支付或数据迁移，不必走严格模式。一句话目标：任务在「分析中」时点「取消」，几秒内结束为 `cancelled`，不再等模型返回。

## Why

现在取消只在阶段之间生效。分析阶段调用模型是一次阻塞调用：Codex 最长可跑 `VIDLENS_CODEX_TIMEOUT`（默认 900 秒），Claude、Gemini 的请求也可能几分钟。这期间点「取消」，任务仍停在「分析中」，直到模型返回才变成已取消；排在后面的任务也只能干等。服务重启时同样要等分析结束（工作线程只等 5 秒，之后任务被当作中断，但 Codex 子进程仍在后台跑）。

## What Changes

- 分析器契约：`Analyzer.analyze` 增加仅限关键字的可选参数 `cancel: CancelToken | None = None`。
- Codex：子进程改为可中断等待；收到取消后结束整个进程组并抛 `JobCancelled`，超时行为不变。
- 流水线：分析放在单独的后台线程里执行，主流程每 0.2 秒检查一次取消；取消时立即结束为 `cancelled`，不等后台线程。
  - 对 Claude、Gemini：已经发出的 HTTP 请求无法撤回，后台线程等它自然结束后丢弃结果，不写任何文件。
- 服务停止（重启）时，分析中的任务同样立即中断，结束为可重试的 `INTERRUPTED`，Codex 子进程随之结束。
- 取消后重试：复用已下载的媒体、转写与截图，直接从分析阶段重新开始（现有行为，补测试）。

## 明确不做

- 不改 Claude、Gemini 的调用方式（不改流式，不主动断开连接）；已发出的请求照常计费或计入免费额度，取消只是不再等待。
- 不给下载、转写、截帧阶段增加新的取消点（它们已有）。
- 不改网页：「取消」按钮在运行中本来就可点，状态变化由现有轮询展示。
- 不改错误码与 API。

## Impact

- 契约：`src/vidlens/stages.py`（Orchestrator 负责）。
- 代码：`src/vidlens/jobs/pipeline.py`、`src/vidlens/analysis/codex.py`、`analyzer.py`、`gemini.py`。
- 测试：`tests/jobs/`、`tests/analysis/test_codex.py`，以及所有分析器替身。
- 规范：`analysis-jobs` 的「取消任务」，`content-analysis` 的「Codex 分析」。
