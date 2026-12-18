## 1. 巡检与自动升级（Orchestrator 实现，独立 Reviewer 审查）

- [x] 1.1 [infra] 巡检测试 `tests/canary/test_canary.py`：YouTube 下载 + 字幕 + 抽帧、YouTube 语音识别、X 下载 + 抽帧；人机验证重试后 skip；修复 `YtDlpSource` 处理器注册耦合并加回归测试；验收：本机 `uv run pytest -m "network or slow" tests/canary` 通过。
- [x] 1.2 [infra] `.github/workflows/canary.yml`（定时 / 手动 / 相关 PR，失败开 issue、恢复关闭）与 `.github/dependabot.yml`（yt-dlp 每天、Actions 每月）；验收：actionlint 通过。
- [ ] 1.3 [infra] 推送后在 PR 上看到 canary 在 Ubuntu 与 macOS 通过，手动触发一次 workflow_dispatch；Reviewer（≠ Implementer）做 Standards 轴审查；验收：检查结果链接写入 verification.md。
