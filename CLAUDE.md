# CLAUDE.md

先读 AGENTS.md，其规则全部适用。

Claude 特有：
- 使用 `/fullstack-workflow` 作为任务入口；OpenSpec 命令为 `/opsx:*`。
- Superpowers 已安装时优先其 skills（test-driven-development、systematic-debugging、verification-before-completion、requesting-code-review）。
- 修改 `src/vidlens/analysis/` 中的 Claude 调用前先加载 `claude-api` skill，不凭记忆写 SDK 用法。
