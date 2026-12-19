# 验证记录：add-local-service（2026-12-19，本机 macOS）

| 检查 | 命令 / 做法 | 结果 |
| --- | --- | --- |
| 语法 | `bash -n scripts/service/install-service.sh` | 通过 |
| 静态检查 | `uvx --from shellcheck-py shellcheck scripts/service/install-service.sh` | 无告警 |
| plist | `install` 内 `plutil -lint`；`plutil -p` 检查无 key / token | 通过，无密钥 |
| 安装启动 | `install` 后轮询 `/api/health` | 首次安装依赖后启动，健康检查 200 |
| 崩溃恢复 | `kill -9` launchd 主进程（uv） | 子进程随进程组退出，端口释放；约 15 秒后自动重启（runs 1→2） |
| 重复安装 | 运行中连续 `install` 3 次 | 每次成功（修复：bootout 异步，先等卸载完成再 bootstrap，并重试） |
| 不覆盖配置 | 在 env 追加标记后重装，比较 shasum | 内容不变，权限仍为 600 |
| 断网 / 远程不可用 | 将克隆 origin 改为无效地址后 `restart` | 日志「更新代码失败…沿用现有代码 e64d45f 启动」，服务正常；恢复地址后「已更新到 origin/main」 |
| 不影响工作目录 | 全程 `git status -sb` | 用户仓库分支与改动不变 |
| ant 登录信息 | 检查克隆内 anthropic 2.22.0 的凭据链（`lib/credentials`）与 analyzer 每次新建客户端 | 支持 `~/.config/anthropic` 配置；登录后无需重启 |

发现并修复的问题：
1. 变量后紧跟全角标点（`$CLONE，`）被 bash 当作变量名一部分，`set -u` 下报 unbound variable —— 改为 `${CLONE}`，并扫描确认无其他同类写法。
2. 运行中重装时 `bootout` 尚未完成即 `bootstrap`，导致服务未加载 —— 新增 `unload`（等待卸载完成）与 `load`（重试）。

独立审查（Reviewer 子 Agent，非实现者）：无阻断问题。已处理：`logs -f` 在日志文件尚未生成时报错（改用 `tail -F`）；`launchd.log` 中的启动早期错误不可见（`logs` 在其非空时一并显示）；配置文件语法错误时静默（改为记录日志并照常启动，已在独立 shell 中验证）；README「上表」应为「下方配置表」。未采纳：删除冗余的 `chmod 600`（保留作防御）。
