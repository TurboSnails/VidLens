## ADDED Requirements

### Requirement: 常驻服务使用 Gemini 与 Codex
常驻服务 SHALL 能读取用户写在本机配置文件中的 `GEMINI_API_KEY`；该文件权限为 600，key SHALL NOT 写入仓库、launchd 配置文件或日志。常驻服务 SHALL 能找到并使用当前用户已登录的 `codex` 命令；找不到时，用户可在配置文件中设置 `VIDLENS_CODEX_BIN`。

#### Scenario: 配置 Gemini key
- **WHEN** 用户在配置文件中写入 `GEMINI_API_KEY` 并重启服务
- **THEN** 健康检查显示 Gemini 已配置，选用 Gemini 的任务能完成分析

#### Scenario: 常驻服务调用 Codex
- **WHEN** 用户已执行 `codex login`，服务以 launchd 的最小 PATH 运行
- **THEN** 健康检查显示 Codex 已配置，选用 Codex 的任务能完成分析

#### Scenario: key 不进日志（安全）
- **WHEN** Gemini 调用失败，服务写日志
- **THEN** 日志包含状态码与原因，不包含 key
