## 1. 巡检与自动升级（Orchestrator 实现，独立 Reviewer 审查）

- [x] 1.1 [infra] 巡检测试 `tests/canary/test_canary.py`：YouTube 下载 + 字幕 + 抽帧、YouTube 语音识别、X 下载 + 抽帧；人机验证重试后 skip；修复 `YtDlpSource` 处理器注册耦合并加回归测试；验收：本机 `uv run pytest -m "network or slow" tests/canary` 通过。
- [x] 1.2 [infra] `.github/workflows/canary.yml`（定时 / 手动 / 相关 PR，失败开 issue、恢复关闭）与 `.github/dependabot.yml`（yt-dlp 每天、Actions 每月）；验收：actionlint 通过。
- [x] 1.3 [infra] 推送后在 PR 上看到 canary 在 Ubuntu 与 macOS 通过；Reviewer（≠ Implementer）做 Standards 轴审查；验收：检查结果链接写入 verification.md。

## 2. 本机定时巡检

- [x] 2.1 [infra] 巡检测试支持 `VIDLENS_CANARY_STRICT_YOUTUBE=1`（人机验证重试后判失败），附离线单测；验收：`tests/canary/test_canary_logic.py` 通过。
- [x] 2.2 [infra] `scripts/canary/local-canary.sh`（跑巡检、通知、开 / 关 issue、日志轮转）与 `install-local-canary.sh`（install / run / status / uninstall，launchd 每周一 10:30）；验收：shellcheck 通过，强制失败的 dry-run 打出通知与 issue 命令，真实 dry-run 3 项全部通过。
- [x] 2.3 [infra] 在用户 Mac 上安装并通过 launchd 实际触发一次；Reviewer 审查脚本；验收：`status` 显示上次退出码 0，结果写入 verification.md。
