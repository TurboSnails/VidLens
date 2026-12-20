# 验证报告：add-remote-access

模式：严格。状态：代码与本地验证完成；**真实 Tailscale 端到端（任务 5.2）待用户在本机安装 Tailscale 后进行**；CI 待推送后补充。

## 本地门禁

| 命令 | 结果 |
| --- | --- |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | already formatted |
| `uv run mypy src` | no issues found in 44 source files |
| `uv run pytest -q` | 780 passed, 6 deselected |
| `bash -n scripts/service/*.sh` | 通过 |
| `node --check src/vidlens/web/static/app.js` | 通过 |
| `openspec validate add-remote-access --strict` | valid |

脚本测试另用系统自带 `/usr/bin/python3`（3.9.6）跑过一遍：43 passed（脚本在 launchd 环境下用的就是它）。

## 场景覆盖

| 规范场景 | 测试 |
| --- | --- |
| 手机提交链接 | `tests/test_main.py::test_both_ports_share_one_queue`（真实 uvicorn 双套接字） |
| 只监听本机地址（安全） | `test_main.py` 的 `remote_server` 夹具断言两个套接字均为 `127.0.0.1`；`test_local_only_by_default` |
| 未配置账号 | `test_main.py::test_invalid_remote_config_keeps_local`、`tests/api/test_remote.py::test_resolve_invalid` |
| 远程端口被占用 | `test_main.py::test_remote_port_busy` |
| 本机访问不变 | `test_remote.py::test_local_needs_no_identity`、`test_local_rejects_cross_site_write`；原有 API 测试全部通过 |
| 本人账号 / 其他账号 / 没有身份头 / 多个身份头 / 身份值异常 | `test_remote.py::test_remote_own_account`、`test_remote_other_account`、`test_remote_no_identity`（页面、静态文件、健康检查、不存在的路径）、`test_remote_multiple_identity`、`test_remote_bad_identity`、`test_unicode_casefold_does_not_match`、`test_remote_rfc2047_identity` |
| 未知套接字默认要求身份 | `test_remote.py::test_unknown_server_requires_identity` |
| websocket | `test_remote.py::test_remote_rejects_websocket` |
| 跨站 / 同域名不同端口 / 没有 Origin / Host 不对 / 被嵌入 | `test_remote_cross_site_write`、`test_remote_origin_must_match_exactly`、`test_remote_write_without_origin`、`test_remote_wrong_host`、`test_frame_and_cache_headers` |
| 远程访问开关：开启 / 未安装未登录未启用证书 / 443 已被占用 / 值不合规 / 不开启公网 / 关闭 | `tests/test_remote_access_script.py`（假 `tailscale`、假 `install-service.sh`、假 `curl`，共 43 个） |
| 查看状态 | `test_remote.py::test_health_remote_status`、`test_health_remote_default`；浏览器见下 |
| 手机上使用（390px） | 浏览器实测，见下 |
| 远程访问时接电源不睡眠 / 用电池或未开启 / 服务停止解除 | bootstrap 静态检查 `test_install_sh_bootstrap_has_conditional_caffeinate`；`pmset -g assertions` 实测待合并后进行（服务从 origin/main 运行） |

## 本机实测（临时实例 8766 / 远程端口 8776，假域名）

- `lsof`：只监听 `127.0.0.1:8766` 与 `127.0.0.1:8776`。
- 本机端口无身份 200；远程端口无身份 403（JSON `FORBIDDEN`），本人身份 200；日志 `远程访问拒绝 reason=no_identity …`。
- 启动输出：`远程访问已开启：https://mac.tail1234.ts.net（转发到 http://127.0.0.1:8776）`。
- 浏览器模拟 390×844：首页、任务详情、报告预览无横向滚动（`scrollWidth` 390）；报告图片宽 318px 不超出；长链接换行；提交按钮与下拉框高度 ≥ 44px；本机页面显示「📱 远程访问已开启：…」。

## 独立审查

1. 架构审查（opus，设计阶段）：修改后通过；阻断项与应改项已在设计中处理（见 design.md）。
2. 脚本实现由子 Agent 完成；Orchestrator 审读后修正 5 处并补测试（拿原版跑新测试会失败 10 个）：Serve 状态读取失败不再当作空闲；确认中断任务之前不做任何改动；443 上有其他路径时不覆盖、不撤销；校验配置文件中已有的端口与账号；健康检查端口取自配置文件。
3. 安全审查（opus，与实现者不同）：无阻断项。应改项均已先写失败测试再修复：
   - Unicode 大小写折叠（U+212A → k）可冒充名单账号 → 身份值只接受 ASCII。
   - 脚本未拒绝远程端口与本机端口相同 → 拒绝，并加测试。
   - 前台 `tailscale serve` 会话占用 443 未识别，且配置在 `serve` 之前写入 → 识别 `Foreground`；改为先校验、再 `serve`、成功后才写配置。
   - nit 处理：脚本正则改为 `fullmatch`；端口只由一处解析；design 注明 `ServerErrorMiddleware` 产生的 500 不带防嵌入头；tasks 文件名更正；补充域名含空白的测试。未处理：审计日志的省略条数只在下一次同类拒绝时汇报（可接受）。

## 端到端（真实 Tailscale）

待进行，见 tasks.md 5.2。

## CI

待推送后补充。
