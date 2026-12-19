## 1. 契约与最窄端到端路径

- [x] 1.1 [contract] 契约：`LlmProvider` 及其显示名、`Job.llm_provider`、配置项（D1）；非法 `VIDLENS_LLM_PROVIDER` 时报错。
  - 文件：`src/vidlens/models.py`、`src/vidlens/config.py`、`tests/test_contracts.py`。
  - 验收：契约测试通过；老 job.json 能读取。
  - 依赖：无。
- [x] 1.2 [backend] 最窄路径：抽出与模型无关的提示词构造（D2）、严格 schema（D3）、共用后处理；`CodexAnalyzer`（D5）；`Pipeline` 按任务选择分析器（D6）；在 `wiring` 中接入。
  - 文件：
    - `analysis/prompt.py`、`analysis/schema_util.py`、`analysis/postprocess.py`、`analysis/analyzer.py`、`analysis/codex.py`
    - `jobs/pipeline.py`、`wiring.py`
    - 对应测试
  - 验收：
    - Claude 的现有测试全部通过，内容块输出不变。
    - Codex 的单元测试覆盖规范的全部场景。
    - 用真实 `codex` 对一个已有任务目录跑出合法的 `VideoAnalysis`。
  - 依赖：1.1。

## 2. Gemini、API 与网页

- [x] 2.1 [backend] `GeminiAnalyzer`（D4），新增 `google-genai` 依赖。
  - 文件：`analysis/gemini.py`、`pyproject.toml`、`uv.lock`、测试。
  - 验收：用假 client 的单元测试覆盖规范的全部场景。有 key 时做真实调用；没有 key 时记为待用户配置。
  - 依赖：1.2。
- [x] 2.2 [backend] API：创建、上传、重试可指定 `provider`；健康检查列出各模型（D7）；任务管理器写入 `llm_provider`。
  - 文件：`api/app.py`、`jobs/manager.py`、`tests/api/`、`tests/jobs/`。
  - 验收：覆盖错误码表与兼容性的测试。
  - 依赖：1.2。
- [x] 2.3 [frontend] 网页：分析模型下拉框、上传带模型、详情显示模型、重试下拉框、健康提示（D8）。
  - 文件：`web/static/index.html`、`app.js`、`style.css`。
  - 验收：`node --check`；浏览器验收。
  - 依赖：2.2。
- [x] 2.4 [docs] README：分析模型一节（配置、key 写在哪里、隐私说明 D10）。
  - 依赖：2.1–2.3。

## 3. 验证

- [x] 3.1 [infra] 本机门禁：ruff、format、mypy、pytest、`node --check`、`openspec validate --strict`。
  - 依赖：2.x。
- [x] 3.2 [e2e] 浏览器验收（临时端口与数据目录）：
  - 选 Codex 提交一个真实视频，完整跑到文档。
  - 一个失败任务换模型重试。
  - Gemini 缺 key 时的说明。
  - 证据：截图存 `evidence/`。
  - 依赖：3.1。
- [x] 3.3 [infra] CI（push 与 PR）通过。
  - 依赖：3.1。
- [x] 3.4 [infra] 独立审查：Reviewer 不能是 Implementer，按 Spec 和 Standards 两个方面审查；有问题修复后复审，最后写 `verification.md`。
  - 依赖：3.2。
