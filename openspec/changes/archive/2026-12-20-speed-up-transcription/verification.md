# 验证报告：speed-up-transcription

## 基准（Apple M4，12.5 分钟中文访谈，`small` int8）

| 方案 | 转写耗时 | 分段数 | 与现在的文字一致度 |
| --- | --- | --- | --- |
| 现在（逐段，beam 5） | 247.2 秒 | 347 | — |
| 逐段，beam 1 | 184.9 秒 | 344 | 98.9% |
| 逐段，cpu_threads=8 | 292.6 秒 | 347 | 100% |
| 批量 8，beam 1，无句内时间戳 | 68.5 秒 | 26 | 96.4% |
| **批量 8，beam 1，句级时间戳（采用）** | **37.8 秒** | 321 | 96.3% |
| 批量 4，beam 1，句级时间戳 | 40.5 秒 | 321 | — |
| 批量 8，beam 5，句级时间戳 | 61.8 秒 | 310 | 94.1% |
| 批量 8，`large-v3-turbo` | 141.1 秒（首次加载 110 秒） | 316 | 输出简体，无法直接比 |
| mlx-whisper small / large-v3-turbo | 约 47 / 63 秒 | 295 / 291 | 有「【音乐】」「《情商》」重复等幻觉 |

一致度用 `difflib.SequenceMatcher` 按字符计算。差异为零星同音字（如「詠/勇」「淡/但」）。

取消间隔：批量 8 时分段产出的最大间隔 12.9 秒，批量 4 时 8.6 秒。

边界：20 秒静音返回空分段；英文语音识别为 `en`，句级时间戳正常。

## 本地门禁

| 命令 | 结果 |
| --- | --- |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 182 files already formatted |
| `uv run mypy src` | no issues found in 42 source files |
| `uv run pytest -q` | 653 passed, 6 deselected（连续 4 次） |
| `uv run pytest -q -m slow` | 2 passed |
| `openspec validate speed-up-transcription --strict` | valid |

另：机器负载很高时（load average 约 18）有一次全量运行出现 1 个失败，未能记下测试名，之后 4 次全量运行均未复现。

## 场景覆盖

| 场景 | 测试 |
| --- | --- |
| 无字幕视频 / 无语音 / 识别中取消 | 现有 `tests/media/test_transcribe.py` 用例（替身改为接受批量参数） |
| 批量识别保留句级时间戳 | `TestBatchedAsr::test_asr_call_options`、`test_real_path_wraps_model_in_batched_pipeline` |

## 端到端（临时实例，端口 8766）

- 上传 12.5 分钟中文音频（Codex 分析）：转写阶段 **38.9 秒**，321 个分段，最长一段 12.4 秒，任务 `done`；报告附录为句级时间戳（`[00:11] 情商所在乎的就是` …）。
- 转写中途取消：从请求到 `cancelled` **10.8 秒**（规范：不晚于当前一批识别完成）。

## 独立审查

审查者（sonnet，与实现者不同）读了 faster-whisper 1.2.1 源码，结论：修改后通过。处理情况：

- should-fix：批量模式下质量阈值不生效、不做温度回退、不带上文提示，代码未说明 → 已在 `_ASR_OPTIONS` 注释与 proposal 中写明。
- nit：`without_timestamps` 注释不准确 → 已改。
- nit：真实路径测试未断言参数 → 已断言 `inner.calls == [_ASR_OPTIONS, _ASR_OPTIONS]`。

## 顺带修复

`tests/api/test_app.py::test_get_report_on_non_done_job_returns_409` 是已有的竞态测试：假流水线可能在取报告前就完成。单独运行时，`d472973` 上 10 次失败 7 次，`1a28006` 上 10 次失败 5 次。现在分析器阻塞到断言结束，10 次 0 失败。

## CI

PR #28，提交 `f7516df`：
- workflow `ci`（push 50604733036、pull_request 50604750456）：ubuntu-latest 与 macos-latest 的 check 全部 success。
- workflow `canary`（50604750442）：首次 ubuntu-latest 失败，原因是 YouTube 对 GitHub 运行器返回「Failed to extract any player response」（不在已归类的人机验证之列），与本变更无关；重跑失败任务后 success。两个平台的 `test_asr_silent_video_produces_empty_transcript`（真实模型走批量识别）通过；YouTube 用例因人机验证跳过。
- 本机（家用网络）运行 `tests/canary/test_canary.py -k speech`：真实下载 YouTube 视频并批量识别，1 passed。

合并为 `8eead9b`。
