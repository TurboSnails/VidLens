## 1. 实现

- [x] 1.1 [contract] `ReportRenderer.render` 新增可选参数 `analyzed_by`。
  - 文件：`src/vidlens/stages.py`。
  - 验收：mypy 通过。
  - 依赖：无。
- [x] 1.2 [backend] `render_markdown`：带时区的时间先转成本机时区；有 `analyzed_by` 时输出「分析模型」一行。流水线按任务的分析模型生成显示名并传入。
  - 文件：`report/markdown.py`、`jobs/pipeline.py`、测试。
  - 验收：
    - 测试固定 `TZ=Asia/Dubai`，UTC 14:55 显示为 18:55。
    - 三种模型各自的显示名正确。
    - 不传 `analyzed_by` 时输出不变。
  - 依赖：1.1。

## 2. 验证

- [x] 2.1 [infra] 本机门禁：ruff、format、mypy、pytest、`openspec validate --strict`。
  - 依赖：1.2。
- [x] 2.2 [e2e] 临时实例实测（独立端口与数据目录）：用 Codex 重试一个任务，报告头部的时间与网页一致，并显示「分析模型：Codex」。
  - 依赖：2.1。
- [x] 2.3 [infra] 独立审查与 CI；写 `verification.md`。
  - 依赖：2.2。
