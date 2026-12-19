# 验证报告（阶段 ⑥）

**Change**：`add-llm-providers`  **模式**：标准  **分支**：`feat/add-llm-providers`（PR #22，合并为 `b67870f`）  **Verifier**：Orchestrator 本机门禁 + 真实 Codex 调用 + 浏览器验收；独立 Reviewer（sonnet，非 Implementer）  **日期**：2026-12-19

## 门禁结果

| 门禁 | 结果 | 证据 |
| --- | --- | --- |
| lint + 格式 | 通过 | `uv run ruff check .`：All checks passed；`ruff format --check`：159 files already formatted |
| 类型（mypy strict） | 通过 | no issues found in 42 source files |
| 单元 / 集成测试 | 通过 | `uv run pytest -q`：598 passed, 6 deselected（rebase 到含 add-audio-upload 的 main 并解决冲突后为 628 passed）（新增 Codex、Gemini、schema、任务路由、API 测试；Codex 与 Gemini 都用替身，不联网） |
| 前端语法 | 通过 | `node --check src/vidlens/web/static/app.js` |
| OpenSpec | 通过 | `openspec validate add-llm-providers --strict`：valid |
| CI | 通过 | PR #22 `8c5404d`：`ci` 两次（push 50504216155 / pull_request 50504239542）均 `check (ubuntu-latest)`、`check (macos-latest)` success；`canary` 50504239655 ubuntu、macOS success |

## 真实调用（本机 codex-cli 0.177.4，ChatGPT 登录）

| 调用 | 结果 |
| --- | --- |
| 探测：1 张图片 + 严格 schema | 6 秒返回符合 schema 的 JSON |
| 探测：模型名不存在 | 退出码 1；`turn.failed` 事件给出原因，确认 D5 的原因提取方式 |
| 探测：未登录（空的 `CODEX_HOME`） | 退出码 1；标准错误为 `Error: Not logged in…`，确认 D5 的未登录判断 |
| 首次用 `VideoAnalysis` 分析「Me at the zoo」 | 失败：Codex 严格模式拒绝 `$ref` 带 `description`。修正 `strict_json_schema`，改为只保留 `$ref`，并加测试 |
| 修正后重跑 | 23 秒；类型判定「内容型 0.99」，中文要点、金句、截图引用（F01–F03）完整 |

## 浏览器验收（真实服务，独立端口 8766 与临时数据目录，验收后已停止并删除）

证据在 `evidence/`：

| 场景 | 结果 | 证据 |
| --- | --- | --- |
| 首页 | 「分析模型」下拉框默认选中 Codex；Gemini 标注「（未配置）」 | `01-gemini-no-key.png` |
| 失败任务换 Gemini 重试（没有 key） | `LLM_NOT_CONFIGURED`：「未找到 Gemini API key。请在 Google AI Studio…创建免费 key，写进服务配置文件的 GEMINI_API_KEY…」；详情显示「分析模型：Gemini」 | `01-gemini-no-key.png` |
| 同一任务换 Codex 重试（抖音，原先因 Claude 组织停用而失败） | 复用已有的下载、转写和 10 张截图，分析耗时 32.8 秒，生成完整中文文档；详情显示「分析模型：Codex」 | `02-retry-with-codex-done.png` |
| 选 Codex 上传本地视频 | 请求为 `POST /api/uploads?provider=codex`；分析耗时 16.3 秒，完成 | `03-upload-with-codex-done.png` |
| 默认模型设为 Gemini，但没有 key | 顶部提示「默认分析模型 Gemini 未配置：请在 Google AI Studio 创建免费 key…」；下拉框默认选中 Gemini | `04-default-gemini-not-configured.png` |

验收中发现一个问题并已修复：打开一个已结束的任务后，详情面板会在 1.5 秒后再重绘一次，把用户在重试下拉框里的选择清掉。现在 `openDetail` 对已结束的任务不再轮询。另外，重试下拉框与按钮垂直对齐。

## 审查

独立 Reviewer 两轴审查：

- **Spec 轴**：三个能力的全部场景均已实现并有测试，D1–D10 与错误码表一致。
- **Standards 轴**：已核对以下各项，均无问题。
  - Codex 子进程：列表传参、只读沙箱、空工作目录、超时后结束整个进程组。
  - `provider` 先经枚举校验再使用；上传接口在接收数据前校验。
  - Gemini key 不进入日志、说明或健康检查。
  - schema 转换不会误删名为 `title` 的属性。
  - 前端只用 `textContent`。
  - Claude 请求内容不变。

结论「修改后通过」。意见处理如下：

1. **S1（should-fix）**：`gemini.py` 直接导入 `httpx2`（以及 `httpx`），但这两个包只是传递依赖。已在 `pyproject.toml` 中显式声明 `httpx>=0.28`、`httpx2>=2.18`。
2. **N1**：`analyzer.py` 中冗余的 `_INCOMPLETE_MSG` 别名已删除。
3. **N2**：仅为确认记录，无需修改。
4. **N3**：`localStorage` 记住选择的逻辑没有自动化测试。项目目前没有浏览器端测试套件，暂不处理，记为已知限制。

复审（同一 Reviewer）：S1、N1 均「已解决」，两处网页修复也核对无误，结论「通过」。复审另提一条 nit（N4）：`httpx` 在 dev 依赖组中重复声明。已从 dev 组删除，只保留主依赖中的 `httpx>=0.28`。

## 已知限制

1. Gemini 只有替身测试，本机没有 key，未做真实调用，中文与看图质量也还没实测。用户配置 `GEMINI_API_KEY` 后，需要补一次真实对比。
2. Codex 的额度与速度取决于用户的 ChatGPT 套餐。`codex exec` 的事件格式与错误文案可能随版本变化，未识别的失败按 `LLM_ERROR` 处理，并附上原文。
3. `localStorage` 记住选择的逻辑没有自动化测试，只经浏览器人工验证。
4. 与 `add-audio-upload` 的冲突（`config.py`、`api/app.py`、`jobs/manager.py`、契约测试）已在 rebase 时解决，两边改动都保留；音频任务的提示词经 `to_prompt_parts` 同样用于 Codex 和 Gemini。

## 结论

- [x] 本机门禁、真实 Codex 调用、浏览器验收、独立审查与复审均通过
- [x] CI 通过，可进入 ⑦
