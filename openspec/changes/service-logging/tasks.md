## 1. 实现

- [x] 1.1 [后端] 日志配置与任务日志。
  - 文件：`src/vidlens/logs.py`（新）、`src/vidlens/__main__.py`、`src/vidlens/jobs/pipeline.py`、`src/vidlens/sources/ytdlp.py`、`tests/test_logs.py`（新）、`tests/jobs/test_pipeline.py`。
  - 验收：覆盖 spec 全部场景。
  - 依赖：无。

## 2. 验证

- [x] 2.1 [infra] 门禁：ruff、format、mypy、pytest、`openspec validate --strict`。依赖：1.1。
- [ ] 2.2 [infra] 独立审查、CI；写 `verification.md`。依赖：2.1。
