# 验证报告（阶段 ⑥）

**Change**：`add-canary-and-ytdlp-updates`  **模式**：快速  **分支/提交**：#3 `1659b34`、#7 `d72d279` 已合入 main，本报告随收尾 PR 提交  **Verifier**：GitHub Actions（CI）+ 独立 Reviewer（sonnet，非 Implementer）  **日期**：2026-12-18

## 门禁结果

| 门禁 | 结果 | 证据 |
| --- | --- | --- |
| lint + 格式 + 类型 | 通过（CI） | `ci` 工作流 `check (ubuntu-latest / macos-latest)`，PR #3、#7 均通过 |
| 单元测试 | 通过（CI） | 305 passed（含离线单测 `test_canary_logic.py`、脚本静态检查 `test_scripts.py`） |
| 工作流 / 脚本静态检查 | 通过 | `actionlint`、`shellcheck` 无告警 |
| CI 巡检（真实网络） | 通过，YouTube 跳过 | PR #7 run 50295160510：两平台 `2 passed, 2 skipped`；X 下载 + 抽帧、whisper 兼容性通过；YouTube 两项因连续 3 次人机验证 skipped（数据中心 IP，符合设计） |
| 本机巡检（真实网络，严格模式） | 通过 | launchd 触发（`install-local-canary.sh run`）：`main@d72d279`，`3 passed in 104.27s`，`last exit code = 0`；YouTube 下载 / 字幕 / 语音识别 / 抽帧真实执行 |
| 告警流程 | 通过（演练） | `VIDLENS_CANARY_FORCE_FAIL=1 VIDLENS_CANARY_DRY_RUN=1`：退出码 1，打出系统通知与 `gh issue create` 命令；日志路径含引号 / 反斜杠时通知参数正确传递 |
| Dependabot | 已生效 | 合入后自动开出 GitHub Actions 升级 PR #4–#6；yt-dlp 锁定版本 2026.12.12 即 PyPI 最新，暂无升级 PR |

## 审查

- #3：Reviewer「有条件通过」。采纳：巡检被取消 / 超时也告警；语音识别断言放宽。未采纳及理由见 PR #3 讨论（JS 运行时为 YouTube 必需、report job 不需要 contents 权限等）。
- #7：Reviewer「有条件通过」。采纳：通知文本改为参数传入 osascript；launchd PATH 补 ffprobe；run 后提示 status。未采纳：dry-run 保留真实的只读 `gh issue list`（有意为之）；plist 由 `plutil -lint` 兜底。
- 安装后实测发现 `run` 提示语句中 `$LOG_DIR` 紧跟全角括号导致 unbound variable（触发本身已成功）；已修复，并新增 `tests/test_scripts.py` 静态检查防止再犯。

## 已知限制

1. CI 巡检中 YouTube 基本总是 skipped；YouTube 覆盖依赖本机巡检（Mac 需在周一 10:30 前后开机或随后唤醒）。
2. Dependabot `uv` 的 `allow: yt-dlp` 过滤待首个 yt-dlp 升级 PR 出现时确认只升级 yt-dlp。
3. 仓库 60 天无活动时 GitHub 会暂停定时工作流。

## 结论

- [x] 全部通过，可进入 ⑦（归档）
