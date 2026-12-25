## 1. 远程端口与身份校验（最窄端到端路径）

- [x] 1.1 [契约/api] 配置项与远程访问中间件（先写失败的测试）
  - 文件：`src/vidlens/config.py`（`remote_port`、`remote_host`、`remote_users`；远程项不合法时只关闭远程，不让 `from_env` 抛错）、新增 `src/vidlens/api/remote.py`（纯 ASGI：身份校验、按端口的 Host/Origin、响应头、审计日志）、`src/vidlens/api/app.py`、`src/vidlens/errors.py`（`FORBIDDEN` 注释）；测试 `tests/api/test_remote.py`。
  - 验收：以伪造的 `scope["server"]` 覆盖 remote-access「远程身份校验」「远程端口的来源与嵌入限制」的全部场景；本机端口行为与现有测试一致。
  - 依赖：无。
- [x] 1.2 [api] 双套接字启动与健康状态
  - 文件：`src/vidlens/__main__.py`、`src/vidlens/api/app.py`（`/api/health` 的 `remote`）；测试 `tests/test_main.py`。
  - 验收：真实 uvicorn 监听两个临时端口：远程端口无身份 403、本人 200；本机端口无身份 200；两边提交的任务在同一列表；未配置账号、端口相同、远程端口被占用时本机端口可用且 `remote.error` 有说明；`lsof` 只见 127.0.0.1。
  - 依赖：1.1。

## 2. 脚本与服务

- [x] 2.1 [infra] `scripts/service/remote-access.sh on|off|status`
  - 验收（假 `tailscale` 记录参数并输出固定 JSON）：覆盖「远程访问开关」全部场景；重复执行不重复写入；保留已有允许账号；不调用 `funnel`（开启）或 `serve reset`；443 被占用时不改动。
  - 依赖：1.2。
- [ ] 2.2 [infra] bootstrap 防睡眠，`on` 确保已有安装升级 bootstrap；`uninstall` 提示先 `off`
  - 文件：`scripts/service/install-service.sh`、`remote-access.sh`。
  - 验收：生成的 bootstrap 仅在配置了 `VIDLENS_REMOTE_USERS` 时运行 `caffeinate -s -w $$`；已有安装执行 `on` 后 bootstrap 被更新；实测 `pmset -g assertions` 出现并在服务停止后消失。
  - 依赖：2.1。

## 3. 网页

- [x] 3.1 [web] 手机布局与远程状态显示
  - 文件：`src/vidlens/web/static/styles.css`、`index.html`、`app.js`（健康提示区显示远程状态，用 textContent）。
  - 验收：浏览器模拟 390×844：无横向滚动；提交、上传入口、任务详情、报告预览可用；截图缩放。本机页面显示远程状态。
  - 依赖：1.2。

## 4. 文档

- [x] 4.1 README「在手机和其他电脑上使用」：安装 Tailscale（Mac 与手机）、启用 HTTPS 证书、`remote-access.sh on/off/status`、开关会重启服务并中断运行中的任务、合盖会睡眠、身份按设备生效（丢失设备在 Tailscale 后台撤销；建议 ACL 只允许本人访问这台 Mac 的 443）、排查办法。依赖：2.2。

## 5. 验收

- [x] 5.1 [infra] 门禁：ruff、format、mypy、pytest、`openspec validate --strict`。依赖：全部。
- [ ] 5.2 [e2e] 真实 Tailscale（用户已安装登录后）：
  - 执行 `on`；从手机（或另一台设备）经 `https://…ts.net` 提交任务并看到报告。
  - 记录后端收到的 Host、`X-Forwarded-For`、`X-Forwarded-Proto`，按实测确认或调整远程 Host 白名单。
  - 从另一台设备发送伪造的 `Tailscale-User-Login: attacker@example.com`，确认后端收到的是真实账号。
  - 本机直连远程端口不带身份头：403。
  - `lsof` 只见 127.0.0.1；`tailscale funnel status` 未开启。
  - 经 Serve 上传超过 500 MB 的文件，不超时、不截断。
  - `off` 后手机无法访问。
  - 依赖：5.1。
- [ ] 5.3 [infra] 独立安全审查（代码）、CI、`verification.md`；合并前用户审批。依赖：5.2。
