模式：快速。理由：只新增一个本机安装脚本（macOS launchd）与文档，不改服务代码、接口或数据格式；与已有的本机巡检安装脚本同构，可随时卸载回滚。一句话目标：用户登录 Mac 后 VidLens 自动在 http://127.0.0.1:8765 运行，崩溃自动重启，不再依赖某个终端或会话一直开着。

## Why

目前服务只能手动 `uv run vidlens` 启动，关掉终端就停；由 Claude Code 代为启动的进程最多运行 2 小时就会被结束。用户要日常使用，需要服务常驻。凭据方面，`ant auth login` 保存的登录信息在 `~/.config/anthropic/`，由 launchd 启动的服务同样能读到；用户若改用 API key，需要一个不进仓库、不写进 launchd 配置文件的安全存放位置。

## What Changes

- 新增 `scripts/service/install-service.sh`：`install` / `uninstall` / `restart` / `status` / `logs`。
- 安装后服务以 LaunchAgent 运行：登录即启动、异常退出自动重启。
- 服务运行在独立的克隆（`~/Library/Application Support/vidlens/app`）里，每次启动先更新到 origin/main；更新失败（如断网）时沿用现有代码继续启动，不阻塞服务。用户的工作目录与分支不受影响。
- 任务数据放在克隆之外（默认 `~/Library/Application Support/vidlens/data`），更新代码不会清掉历史任务。
- 可选配置文件 `~/Library/Application Support/vidlens/env`（权限 600），用于 `ANTHROPIC_API_KEY` 与 `VIDLENS_*` 设置；安装时生成注释模板，已有文件不覆盖。
- README 增加「常驻运行」一节。

## Impact

- 新能力：`local-service`。
- 不改 `src/`、不改接口与数据格式；CI 不受影响。
