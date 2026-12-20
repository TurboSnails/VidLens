## Context

- 流水线在工作线程里顺序跑各阶段；`CancelToken`（`threading.Event` 包装）由 `JobManager.cancel` / `stop` 触发，各阶段在阶段之间调用 `raise_if_cancelled()`。下载、转写、截帧内部已有取消点。
- 分析阶段 `analyzer.analyze(meta, transcript, frames, job_dir)` 是一次阻塞调用：
  - Codex：`run_subprocess` 用 `Popen.communicate(timeout=codex_timeout_s)` 等待，超时后 `killpg` 结束进程组。
  - Claude：`client.beta.messages.create(...)`，非流式。
  - Gemini：`client.models.generate_content(...)`，HTTP 超时 600 秒。
- 三个分析器都不写任务目录：Codex 只写自己的临时目录，`analysis.json` 由流水线在拿到结果后写入。

## Goals / Non-Goals

Goals：分析中取消约 1 秒内生效；Codex 子进程随取消结束；服务停止不再被分析阻塞。

Non-Goals：撤回已发出的 Claude / Gemini 请求；改网页；新增错误码。

## Decisions

### D1 契约：`analyze(..., *, cancel: CancelToken | None = None)`

- 在 `stages.py` 的 `Analyzer.analyze` 增加仅限关键字、默认 `None` 的参数。现有按位置传参的调用方不受影响。
- 流水线总是传 `cancel=`，因此仓库内所有实现与测试替身都要接受这个参数（一次改齐）。
- 备选：通过构造函数或线程局部变量传令牌。否决，因为令牌是每个任务一个，显式参数最直白。

### D2 流水线：分析放进后台线程，主流程轮询取消

- `_run_analysis(analyzer, ..., cancel)`：
  - 启动一个守护线程（`daemon=True`，名称 `vidlens-analyze-<job_id>`）执行 `analyze`，结果或异常存入一个只在本次调用里使用的容器，完成时置位 `done` 事件。
  - 主流程循环 `done.wait(0.2)`，每次醒来检查 `cancel.cancelled`；已取消就抛 `JobCancelled`，不再等这个线程。
  - 线程结束后：有异常就原样抛出（`VidLensError`、`JobCancelled` 与其他异常走现有分支），否则返回结果。
- 不用 `ThreadPoolExecutor`：它的 `shutdown` 和解释器退出时都会等待线程结束，会把被放弃的调用拖到服务停止时。
- 被放弃的线程：
  - 稍后返回的结果或异常只留在那个容器里，没有人读取。异常以 `debug` 级别记录，不写入任务。
  - 守护线程不阻止进程退出。
  - 同一任务被立即重试时，新旧两次分析可能同时在跑；它们都不写任务目录，因此互不干扰，只有新的一次结果会被写入。
- 轮询间隔 0.2 秒：取消延迟上限约 0.2 秒加上状态写盘时间，满足「约 1 秒」。

### D3 Codex：可中断的子进程等待

- `run_subprocess(args, stdin, env, timeout_s, cancel)`：
  - 标准输入、输出、错误都改用临时目录中的文件，而不是管道。这样等待时不需要读管道，也不会因提示词很长而写满管道缓冲区。
  - 循环 `proc.wait(timeout=0.2)`，期间检查截止时间（`time.monotonic()`）与 `cancel.cancelled`。
  - 取消：`killpg(SIGKILL)`，`wait()` 回收进程，抛 `JobCancelled`。
  - 超时：同上结束进程组，抛 `subprocess.TimeoutExpired`（现有错误映射不变）。
- `CodexAnalyzer.analyze` 把 `cancel` 传给 runner；`JobCancelled` 从 `with TemporaryDirectory()` 中抛出，临时目录随之删除。
- runner 替身签名同步加 `cancel` 参数。

### D4 Claude / Gemini：只在发请求前检查

- 两个分析器接受 `cancel` 参数，在发请求前调用 `raise_if_cancelled()`。请求本身不改；中途取消由 D2 放弃等待。
- 代价：被放弃的请求照常计费（Claude）或计入免费额度（Gemini）。写进 README 的取消说明。

### D5 服务停止

`JobManager.stop` 已经先置停止标记再取消令牌，并 `join(timeout=5)`。有了 D2 之后，分析中的任务在 0.2 秒内返回，工作线程能在 5 秒内退出，任务按现有逻辑改写为 `INTERRUPTED`。不需要改 `manager.py`。

## 错误码与状态

| 情形 | 任务状态 | 错误码 |
| --- | --- | --- |
| 分析中被用户取消 | `cancelled` | 无 |
| 分析中服务停止 | `failed` | `INTERRUPTED`（现有） |
| Codex 超时 | `failed` | `LLM_ERROR`（现有） |
| 被放弃的调用稍后失败 | 保持 `cancelled` | 不写入 |

API 与错误码不变。

## 兼容性

- 契约参数可选，按位置传参的旧调用仍可用；仓库外没有分析器实现。
- 任务数据格式不变；已存在的任务不受影响。
- 回滚：还原本次提交即可，没有数据迁移。

## 测试替身

- 流水线：`BlockingAnalyzer`，在 `threading.Event` 上阻塞，可选择稍后返回结果或抛错，用来模拟慢调用与「被放弃后返回」。
- Codex：
  - 用 runner 替身验证取消参数被传入、`JobCancelled` 原样抛出。
  - `run_subprocess` 用真实子进程测试（不调用 codex）：一个 Python 脚本再启动一个 `sleep` 孙进程，取消或超时后断言两者都已结束、耗时小于 2 秒。
- Claude / Gemini：用现有客户端替身，验证已取消时不发请求。

## Risks / Trade-offs

- 被放弃的 HTTP 请求还会占用一个线程直到返回（Gemini 最长 600 秒）。个人自用、一次一个任务，可接受。
- 进程组用 `SIGKILL` 结束，Codex 没有机会清理；它以 `--ephemeral` 运行、工作目录是我们的临时目录，没有需要它清理的状态。
