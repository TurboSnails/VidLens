## 1. 实现

- [x] 1.1 [test] 巡检中 YouTube 样例一轮只下载一次。
  - 文件：`tests/canary/test_canary.py`、`tests/canary/test_canary_logic.py`。
  - 验收：离线测试证明两个用例共用一次下载；人机验证时总共只尝试 3 次；严格模式仍判失败。真实 YouTube 两个用例跑一次。
  - 依赖：无。
- [x] 1.2 [test] 修复 `test_upload_multi_batch_content_intact` 的竞态，以及同类的 `test_upload_success_201`（断言 `queued` 时任务可能已开始运行）。
  - 文件：`tests/api/test_upload.py`。
  - 验收：先用延时稳定复现失败，修复后同样延时下通过；仍逐字节校验落盘内容。
  - 依赖：无。
- [x] 1.3 [frontend] 取消、重试失败时显示原因。
  - 文件：`src/vidlens/web/static/app.js`。
  - 验收：失败原因用 `textContent` 显示，自动刷新后仍在；再次操作或切换任务时清除；请求中按钮禁用；重试失败且任务不在排队或运行中时，不开始轮询。
  - 依赖：无。
- [x] 1.4 [infra] CI 触发条件去重；更新 `AGENTS.md`。
  - 文件：`.github/workflows/ci.yml`、`AGENTS.md`。
  - 依赖：无。

## 2. 验证

- [x] 2.1 [infra] 本机门禁：ruff、format、mypy、pytest、`node --check`、`openspec validate --strict`。依赖：1.1–1.4。
- [x] 2.2 [e2e] 浏览器实测取消、重试失败时的提示。依赖：1.3。
- [ ] 2.3 [infra] 独立审查与 CI；写 `verification.md`。依赖：2.1、2.2。
