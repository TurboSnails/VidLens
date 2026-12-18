模式：快速。理由：只新增 CI 工作流、依赖升级配置和联网测试，不改用户可见行为；顺带修复一处模块导入耦合（单文件、有回归测试）。不涉及数据、认证或部署。

## Why

VidLens 依赖 yt-dlp 访问 YouTube / X，平台改版会让下载链路随时失效，而 `uv.lock` 锁定的 yt-dlp 版本会越来越旧。目前联网测试只在本机手动跑过，失效要等用户使用时才发现。

## What Changes

- 新增定时巡检工作流 `.github/workflows/canary.yml`：每周一在 Ubuntu 与 macOS 上，用真实 YouTube、X 视频跑 解析 → 下载 → 字幕 / 语音识别 → 抽帧；也可手动触发，并在依赖、`sources/`、`media/` 改动的 PR 上运行。
- 定时 / 手动巡检失败时自动开 issue（已有则追加评论），恢复后自动评论并关闭。
- 新增 `.github/dependabot.yml`：每天检查 yt-dlp 新版并开升级 PR（触发 ci 与巡检）；GitHub Actions 版本每月检查。
- 新增巡检测试 `tests/canary/test_canary.py`（`network` 标记，默认跳过）。YouTube 人机验证时间隔重试 3 次，仍失败记为 skip（结果不确定）；X 用两条样例推文，任一可用即通过。
- 新增本机定时巡检（`scripts/canary/`，macOS launchd）：GitHub 托管 runner 的 IP 几乎总被 YouTube 人机验证拦截，YouTube 用例只能 skip；改由用户的 Mac 每周一在干净的 main 克隆里跑同一套巡检，YouTube 人机验证重试后仍失败算失败，失败时发系统通知并开独立的 GitHub issue，恢复后关闭。
- 修复：`YtDlpSource` 依赖调用方先导入 `url.py` 才能注册平台处理器，单独使用时报“未注册处理器”。改为由 `ytdlp.py` 自行导入处理器模块。

## 明确不做

- 不自动合并 yt-dlp 升级 PR（需要仓库开启 auto-merge，属于仓库设置变更，留给用户决定）。
- 不升级 yt-dlp 以外的 Python 依赖（PyAV 等有兼容性限制，单独处理）。
- 不在 CI 或本机巡检中使用 YouTube cookies 等账号凭据。
- 本机巡检只支持 macOS（launchd），不做 Linux/Windows 定时器；Mac 关机时当次巡检不补跑。
- 不改应用本身的人机验证重试策略（只在巡检测试里重试）。

## Capabilities

### New Capabilities
- `maintenance-automation`: 真实平台定时巡检、失败告警与 yt-dlp 自动升级 PR。

### Modified Capabilities
（无）

## Impact

- 新增：`.github/workflows/canary.yml`、`.github/dependabot.yml`、`tests/canary/`、`scripts/canary/`。
- 本机：安装后写入 `~/Library/LaunchAgents/com.vidlens.canary.plist`、`~/Library/Application Support/vidlens-canary/`（巡检用克隆）、`~/Library/Logs/vidlens-canary/`；`install-local-canary.sh uninstall` 移除定时任务。
- 修改：`src/vidlens/sources/ytdlp.py`（导入处理器模块），`tests/sources/test_ytdlp.py`（回归测试）。
- 定时工作流只在默认分支运行；仓库 60 天无活动时 GitHub 会暂停定时任务。
- 回滚：revert 本变更即可，无数据影响。
