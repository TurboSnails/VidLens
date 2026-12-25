## 1. 实现

- [x] 1.1 [后端] 链接识别、标题读取、B 站搜索与核对，接入流水线。
  - 文件：`src/vidlens/sources/{weixin_channels,url}.py`、`src/vidlens/{models,wiring}.py`、`tests/sources/{test_weixin_channels,test_url}.py`、`tests/{test_wiring,test_contracts}.py`。
  - 验收：覆盖 `link-resolution` 变更的全部场景；真实链接解析到 B 站同款。
  - 依赖：无。
- [x] 1.2 [前端] 文案与任务详情的来源说明；README。
  - 文件：`src/vidlens/web/static/{index.html,app.js}`、`README.md`。
  - 验收：浏览器中可见来源说明，链接可打开。
  - 依赖：1.1。

## 2. 验证

- [x] 2.1 [infra] 门禁：ruff、format、mypy、pytest、`node --check`、`openspec validate --strict`。依赖：1.1、1.2。
- [x] 2.2 [infra] 独立审查、CI、真实链接完整走通；写 `verification.md`。依赖：2.1。
