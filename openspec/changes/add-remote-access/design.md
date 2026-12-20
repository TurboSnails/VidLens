## Context

- 服务：`vidlens` 入口用 `uvicorn.run(app, host="127.0.0.1", port=8765)`。
- 现有防护（issue 12）：
  - `TrustedHostMiddleware` 只允许 Host 为 `127.0.0.1` / `localhost`，防 DNS rebinding。
  - 非 GET/HEAD/OPTIONS 请求的 Origin 主机必须在同一允许列表，否则 403 `FORBIDDEN`。
- 常驻服务：launchd 运行 `bootstrap.sh`，最后 `exec uv run --frozen vidlens`；配置来自权限 600 的 `~/Library/Application Support/vidlens/env`。
- Tailscale Serve（官方文档 kb/1312、kb/1242，2026-01 校验）：
  - 把 `https://<设备>.<tailnet>.ts.net` 转发到 `http://127.0.0.1:<port>`，仅 tailnet 内可达。
  - 为来自用户账号的请求注入 `Tailscale-User-Login`、`Tailscale-User-Name`；**客户端自带的同名请求头会被移除**，防伪造。
  - 来自打了 tag 的设备、以及 Funnel（公网）的请求**不带**身份头。
  - 文档建议后端只绑定本机，因为能直连后端的人可以自己伪造请求头。
  - 文档**没有说明**后端收到的 Host 头是什么；转发来源地址同样是 `127.0.0.1`。
  - `--bg` 配置在重启后自动恢复；需要在管理后台启用 HTTPS 证书。

## Goals / Non-Goals

Goals：手机与其他电脑通过 Tailscale 访问全部功能（提交、上传、取消、重试、看报告、下载）；只有用户本人的 Tailscale 账号能进；本机访问方式不变。

Non-Goals：见 proposal「明确不做」。

## Decisions

### D1 独立的远程端口：只有实际绑定的本机套接字免校验

- 远程请求经 Tailscale 转发后来源同样是 `127.0.0.1`，Host 头行为也没有文档保证，无法可靠区分「本机浏览器」和「经 Tailscale 来的请求」。
- 做法：同一进程、同一应用对象，uvicorn 同时监听两个本机套接字：
  - 本机端口 `127.0.0.1:8765`：行为与现在相同。
  - 远程端口 `127.0.0.1:<VIDLENS_REMOTE_PORT>`（默认 8775）：只给 Tailscale Serve 用。
- **判断方向（失败即拒绝）**：只有 `scope["server"]` 等于实际绑定的本机套接字地址（bind 后 `getsockname()` 得到的 `("127.0.0.1", 本机端口)`）的请求免校验；其余一律要求身份，包括 `scope["server"]` 为空、测试端口与配置不一致、将来新增的套接字。
  - 已核实（uvicorn 0.58 `h11_impl.py` / `httptools_impl.py`）：`scope["server"]` 来自各套接字自身的 `getsockname()`，`ProxyHeadersMiddleware` 只改 `client` 与 `scheme`。
- 启动：开启远程时 `__main__` 自建两个套接字（设 `SO_REUSEADDR`，不设 `SO_REUSEPORT`），调用 `uvicorn.Server(config).run(sockets=[local, remote])`，自己打印两个监听地址。lifespan 只运行一次，`JobManager` 只有一个（已核实）。
- 启动时校验：`remote_port` 必须与 `port` 不同；远程配置不合法（端口非整数、账号为空、域名不合规则）时**只关闭远程端口**并记录错误，本机端口照常启动。
- 远程端口绑定失败（如被占用）：记录错误，本机端口照常启动；状态见 D7。
- 备选：两个进程（任务管理器无法共享）、监听 `0.0.0.0` 加密码（暴露在局域网，与用户选择不符），均否决。

### D2 远程身份校验：最外层的纯 ASGI 中间件

- 实现为纯 ASGI 中间件，**最后添加（用户中间件中的最外层）**，在 Host/Origin 检查、所有路由、`/static` 挂载与异常处理器之前执行。Starlette 固定把 `ServerErrorMiddleware` 放在用户中间件之外，它只把未捕获异常转成 500，不会让请求绕过校验；这类 500 响应不带防嵌入与禁止缓存头（可接受，记录在案）。
- 非 `http` 类型的连接（如 `websocket`）在远程端口一律拒绝。`lifespan` 不受影响。
- 远程请求按顺序检查，任一不满足即 403：
  1. 恰好一个 `Tailscale-User-Login` 请求头。缺失：Funnel 流量、打 tag 的设备、绕过 Serve 直连。多个：防止 Serve 去头失效时攻击者先塞一个伪造值。
  2. 值以 `=?` 开头时按 RFC 2047 解码，解码失败即拒绝；去首尾空白后不得为空，不得含逗号、空白或控制字符。
  3. 转小写后，与 `VIDLENS_REMOTE_USERS`（逗号分隔、去空白、转小写、忽略空项）组成的集合**精确比较**，不做子串匹配。
- 403 响应：`/api/` 路径返回 `{"error":{"code":"FORBIDDEN","message":"只允许本人的 Tailscale 账号访问"}}`，其他路径返回一行纯文本；不回显请求头内容。
- 审计：每次拒绝记一条 warning，包括原因类别（`no_identity`、`multiple_identity`、`bad_identity`、`not_allowed`、`bad_origin`、`websocket`）、方法、路径、`X-Forwarded-For` 中的设备地址；`not_allowed` 时记录被拒账号。同类日志每分钟最多 20 条，超出部分只计数。
- 本机端口不看身份头：本机进程本来就能直接访问本机端口，远程端口不增加新的暴露面。

### D3 按端口区分的 Host、Origin 与响应头

| | 本机端口 | 远程端口 |
| --- | --- | --- |
| 允许的 Host | `127.0.0.1`、`localhost`（现有） | 只允许 `VIDLENS_REMOTE_HOST`（端到端验收实测 Serve 实际传的 Host；若被改写为 `127.0.0.1`，按实测值调整并记入 verification） |
| 写请求的 Origin | 主机名为 `127.0.0.1` / `localhost`（现有，不变） | 必须完整等于 `https://<VIDLENS_REMOTE_HOST>`（比较 scheme、主机、端口）；没有 Origin 时必须有 `Sec-Fetch-Site: same-origin`，否则 403 |

- Host 不合规：400（沿用 TrustedHost 行为，改为按端口选择白名单的自定义中间件）。
- 所有响应加 `X-Frame-Options: DENY` 与 `Content-Security-Policy: frame-ancestors 'none'`，防止点击劫持（远程身份是按设备自动附带的，等同自动携带的凭据）。`/api/` 响应加 `Cache-Control: no-store`。
- 本机端口的 Origin 只比主机名、缺 Origin 放行，是已有行为，本变更不改（记为后续改进）。

### D4 开关脚本 `scripts/service/remote-access.sh on|off|status`

- 找命令行：优先 `PATH` 中的 `tailscale`（App 设置里「CLI integration」安装）；其次 `/Applications/Tailscale.app/Contents/MacOS/Tailscale`（设 `TAILSCALE_BE_CLI=1`）。两种方式都在端到端时实测。
- 读取状态（`tailscale status --json`，用 `/usr/bin/python3 -I` 解析）：
  - `BackendState` 必须为 `Running`，否则提示登录或连接。
  - 账号取 `User[str(Self.UserID)].LoginName`；`Self.Tags` 非空或账号为 `tagged-devices` 时拒绝，提示用 `--user <账号>` 指定。
  - 域名取 `Self.DNSName` 去掉末尾的点；`CertDomains` 不含该域名时提示先在管理后台启用 HTTPS 证书，并退出（避免 `serve` 卡在等待确认）。
  - 校验：域名 `^[a-z0-9.-]+$`，账号 `^[A-Za-z0-9._%+@-]+$`，不合规则退出。
- 写配置：
  - 配置文件不存在（服务未安装）时报错。
  - 用同目录临时文件（umask 077）写好后 `mv`，保持 600。
  - 只替换未注释的同名行；值加单引号。
  - `VIDLENS_REMOTE_USERS` 已有其他账号时保留，并加入当前账号（不覆盖用户手工添加的账号）。
- Serve：
  - 先读 `tailscale serve status --json`。443 已指向其他目标时报错退出，不覆盖。
  - 443 空闲或已指向 `http://127.0.0.1:<remote_port>` 时执行 `tailscale serve --bg --https=443 http://127.0.0.1:<remote_port>`。
  - 从不调用 `funnel` 或 `serve reset`。
- 服务：
  - 检查 bootstrap 是否含防睡眠逻辑，没有则重新执行 `install-service.sh install`（不覆盖配置文件）。
  - 有运行中的任务时提示「重启会中断正在运行的任务」并询问是否继续（`--yes` 跳过）。
  - 重启后轮询本机 `/api/health` 的 `remote` 字段，打印手机上要打开的网址或错误。
- `off`：只在 443 正好指向本服务时执行 `tailscale serve --https=443 off`；删除三项配置；重启服务。
- `status`：显示配置、`serve status`、`funnel status`（应为未开启）、`/api/health` 的 `remote` 字段；配置的域名与当前 Tailscale 域名不一致时提示重新执行 `on`。
- `install-service.sh uninstall`：提示先执行 `remote-access.sh off`。

### D5 防止睡眠（属于 local-service 能力）

- `bootstrap.sh` 在 `exec uv run` 之前：读取配置后，若 `VIDLENS_REMOTE_USERS` 非空，后台启动 `caffeinate -s -w $$`。
  - `-s`：只在接电源时阻止系统睡眠，屏幕照常熄灭。
  - `-w $$`：跟随服务进程退出（`exec` 后同一 PID）。
- 未开启远程访问时不启动 caffeinate。笔记本合盖仍会睡眠（系统行为，写进 README）。
- 已安装的服务需要重新生成 bootstrap，由 D4 的 `on` 自动处理。

### D6 手机布局

- 在 `styles.css` 增加 `@media (max-width: 640px)`：
  - 单列布局；输入框、下拉框、按钮占满宽度，触控高度至少 44px。
  - 任务详情与报告预览占满宽度；图片 `max-width: 100%`，表格与代码块横向滚动。
- 文件选择沿用 `<input type=file>`，手机上可选相册或文件。

### D7 远程状态可见

- 本机端口与远程端口的 `/api/health` 增加 `remote: {enabled, url, error}`：
  - `enabled`：远程端口是否在监听。
  - `url`：`https://<remote_host>`。
  - `error`：配置不合法或绑定失败的中文说明。
- 本机网页的健康提示区显示「远程访问已开启：https://…」，或者显示错误。

## 错误码与兼容

| 情形 | 端口 | 结果 |
| --- | --- | --- |
| 本机浏览器访问 | 本机 | 与现在相同 |
| 用户本人经 Tailscale 访问 | 远程 | 正常 |
| tailnet 中其他账号（含被分享设备的人） | 远程 | 403 `FORBIDDEN` |
| 打 tag 的设备、Funnel、无身份头、多个身份头、身份值异常 | 远程 | 403 `FORBIDDEN` |
| websocket 等非 http 连接 | 远程 | 拒绝 |
| Host 不在该端口的白名单 | 任一 | 400 |
| Origin 不完整匹配，或无 Origin 且非 same-origin 的写请求 | 远程 | 403 `FORBIDDEN` |
| 其他网站发起的写请求 | 本机 | 403 `FORBIDDEN`（现有） |
| 远程配置缺失或不合法、远程端口绑定失败 | — | 远程端口不开启，本机端口照常；`/api/health` 的 `remote.error` 说明原因 |

- API、数据格式、错误码不变；新增配置项默认关闭，旧配置文件无需修改。
- 回滚：`remote-access.sh off`，或还原提交。

## 新依赖

无新的 Python 依赖。外部依赖 Tailscale 由用户安装，代码只通过请求头与之交互。测试中用 TestClient / 真实 uvicorn 套接字模拟 Serve 注入的请求头，不需要真实 Tailscale。

## 威胁与对策

| 威胁 | 对策 |
| --- | --- |
| 公网扫描 | 服务只监听 127.0.0.1；不用 Funnel；Funnel 流量没有身份头，即使误开也会 403 |
| tailnet 内其他账号或设备 | 账号白名单（集合精确比较）；tag 设备无身份头被拒 |
| 伪造 `Tailscale-User-Login` | Serve 移除客户端自带的同名头；多个身份头即拒绝；能直连远程端口的只有本机进程（本来就能访问本机端口）；端到端实测伪造头被替换 |
| 手机上其他网页借身份发请求（CSRF） | 远程端口 Origin 完整比较；无 Origin 时要求 `Sec-Fetch-Site: same-origin` |
| 同一域名下 Serve 的其他端口 | Origin 比较包含端口 |
| 点击劫持 | `X-Frame-Options: DENY`、`frame-ancestors 'none'` |
| DNS rebinding | 远程端口只接受 ts.net 域名；本机端口只接受 127.0.0.1 / localhost |
| 配置写错导致开放 | 未配置账号或配置不合法则不开远程端口 |
| 写入配置文件时的命令注入 | 脚本严格校验域名与账号、加单引号、原子写入 |
| 服务停止期间其他本机程序占用 8775 接收转发 | 与 8765 被占用同级风险，本机程序本来就可信；不另做防护 |
| 本人账号下的丢失设备 | 身份按设备生效；README 说明在 Tailscale 后台撤销设备，建议用 ACL 只允许本人访问这台 Mac 的 443 |

## Risks / Trade-offs

- 依赖 Tailscale 的去头行为（文档明确保证）。若未来版本改变，白名单仍挡住非本人账号，但同一 tailnet 内的设备有可能伪造本人账号；个人 tailnet 只有用户自己的设备，可接受。
- 防睡眠增加耗电（只在接电源时）。
- Host 头行为没有文档：D3 两种情况都允许；端到端验收时记录实际值。

## Open Questions

- 用户需要自行安装 Tailscale（Mac 与手机）、登录同一账号，并在管理后台启用 HTTPS 证书。端到端验收依赖这一步。
