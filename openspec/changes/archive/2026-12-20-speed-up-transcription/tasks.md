## 1. 实现

- [x] 1.1 [media] 语音识别改用批量推理
  - 文件：`src/vidlens/media/transcribe.py`、`tests/media/test_transcribe.py`。
  - 验收：测试断言调用参数（`vad_filter=True`、`batch_size=8`、`beam_size=1`、`without_timestamps=False`）；真实路径用 `BatchedInferencePipeline` 包装缓存的模型；原有字幕、无语音、取消、出错测试通过。
  - 依赖：无。

## 2. 验收

- [x] 2.1 [infra] 本机门禁：ruff、format、mypy、pytest、`openspec validate --strict`；`slow` 标记的真实模型测试通过。
  - 依赖：1.1。
- [x] 2.2 [e2e] 临时实例（独立端口与数据目录）上传 12.5 分钟中文音频，记录转写阶段耗时，任务完成为 `done`，报告附录为句级分段。
  - 依赖：2.1。
- [x] 2.3 [infra] 独立审查与 CI；写 `verification.md`。
  - 依赖：2.2。
