## 1. 契约

- [x] 1.1 [契约] `models.py` 增加 `Job.source_job_id`。owner：Orchestrator。验收：老 `job.json` 可读取。依赖：无。

## 2. 实现（2.1 与 2.2 文件不重叠，可并行）

- [x] 2.1 [后端] 重新分析、版本列表、删除、列表数量。
  - 文件：`src/vidlens/jobs/{store,manager,pipeline}.py`、`src/vidlens/api/app.py`、`tests/jobs/`、`tests/api/`。
  - 验收：覆盖 spec 中全部后端场景，含并发（删除与重试、重新分析、领取任务）与安全场景。
  - 依赖：1.1。
- [x] 2.2 [网页] 重新分析、版本跳转、删除确认、显示更多、列表显示模型。
  - 文件：`src/vidlens/web/static/{app.js,index.html,styles.css}`。
  - 验收：浏览器中走通 spec 全部网页场景；窄屏可用；无控制台错误。
  - 依赖：1.1（按 design 的接口开发）。

## 3. 验证

- [x] 3.1 [infra] 门禁：ruff、format、mypy、pytest、`node --check`、`openspec validate --strict`。依赖：2.1、2.2。
- [x] 3.2 [qa] 真实浏览器走查与一次真实换模型分析。依赖：2.1、2.2。
- [x] 3.3 [infra] 独立审查与 CI；README 用法；写 `verification.md`。依赖：3.1、3.2。
