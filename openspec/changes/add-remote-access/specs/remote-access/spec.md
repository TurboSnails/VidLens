## ADDED Requirements

### Requirement: 经 Tailscale 远程访问
系统 SHALL 在远程配置完整且合法（`VIDLENS_REMOTE_PORT`、`VIDLENS_REMOTE_HOST`、`VIDLENS_REMOTE_USERS`）时，额外监听本机远程端口 `127.0.0.1:<VIDLENS_REMOTE_PORT>`，供 Tailscale Serve 转发；服务 SHALL NOT 监听本机以外的地址。远程端口与本机端口共用同一任务队列，提供相同的页面与 API。远程配置缺失、不合法、与本机端口相同或绑定失败时，SHALL 只关闭远程端口并在健康检查中说明原因，本机端口照常可用。

#### Scenario: 手机提交链接
- **WHEN** 用户在手机上（已登录本人 Tailscale 账号）打开 `https://<这台 Mac>.<tailnet>.ts.net` 并提交 YouTube 链接
- **THEN** 任务进入与本机相同的队列，手机上可看到进度并在完成后预览、下载报告

#### Scenario: 只监听本机地址（安全）
- **WHEN** 已开启远程访问
- **THEN** 服务监听的地址只有 `127.0.0.1:8765` 与 `127.0.0.1:<远程端口>`

#### Scenario: 未配置账号
- **WHEN** 配置了远程端口与域名，但 `VIDLENS_REMOTE_USERS` 为空
- **THEN** 不开启远程端口，日志记录原因，本机端口照常可用

#### Scenario: 远程端口被占用
- **WHEN** 远程端口已被其他程序占用
- **THEN** 本机端口照常可用，健康检查的 `remote.error` 说明远程端口无法监听

#### Scenario: 本机访问不变
- **WHEN** 已开启远程访问，用户在这台 Mac 上打开 `http://127.0.0.1:8765`
- **THEN** 无需任何身份信息即可使用，行为与开启前相同

### Requirement: 远程身份校验
除实际绑定的本机端口套接字外，系统收到的每个请求 SHALL 恰好携带一个 `Tailscale-User-Login` 请求头，其值（以 `=?` 开头时按 RFC 2047 解码，去首尾空白，转小写）SHALL 非空、不含逗号、空白或控制字符，且与 `VIDLENS_REMOTE_USERS` 中的某一项完全相同；否则 SHALL 返回 403 `FORBIDDEN`，不执行任何操作，不回显请求头内容，并记录一条注明原因类别的警告日志（限频）。该校验 SHALL 在所有路由、静态文件与错误处理之前执行；远程端口上的非 HTTP 连接（如 websocket）SHALL 被拒绝。

#### Scenario: 本人账号
- **WHEN** 远程端口收到 `Tailscale-User-Login: Me@Example.com`，允许账号为 `me@example.com`
- **THEN** 请求正常处理

#### Scenario: 其他账号（安全）
- **WHEN** 远程端口收到 `Tailscale-User-Login: guest@example.com` 的创建任务请求
- **THEN** 返回 403 `FORBIDDEN`，不创建任务，日志记录原因 `not_allowed`

#### Scenario: 没有身份头（安全）
- **WHEN** 远程端口收到不带 `Tailscale-User-Login` 的请求（如 Funnel 公网流量、打 tag 的设备、绕过 Serve 直连）
- **THEN** 返回 403 `FORBIDDEN`，包括页面、静态文件、截图、健康检查与不存在的路径

#### Scenario: 多个身份头（安全）
- **WHEN** 远程端口收到两个 `Tailscale-User-Login` 头，第一个是 `me@example.com`
- **THEN** 返回 403 `FORBIDDEN`

#### Scenario: 身份值异常（安全）
- **WHEN** 身份头为空、RFC 2047 解码失败，或为 `me@example.com,guest@example.com`、`me@example.com.evil` 之类的值
- **THEN** 返回 403 `FORBIDDEN`

#### Scenario: 未知套接字默认要求身份（安全）
- **WHEN** 请求所在的服务器地址不是实际绑定的本机端口（如为空，或是测试中的其他端口）
- **THEN** 按远程请求校验身份

#### Scenario: websocket（安全）
- **WHEN** 远程端口收到 websocket 连接请求
- **THEN** 连接被拒绝

### Requirement: 远程端口的来源与嵌入限制
远程端口 SHALL 只接受 Host 为 `VIDLENS_REMOTE_HOST` 的请求（否则 400）。远程端口的写请求（非 GET、HEAD、OPTIONS）SHALL 带有与 `https://<VIDLENS_REMOTE_HOST>` 完全相同的 Origin（比较协议、主机与端口），或在没有 Origin 时带有 `Sec-Fetch-Site: same-origin`，否则 SHALL 返回 403 `FORBIDDEN`。所有响应 SHALL 禁止被其他页面嵌入（`X-Frame-Options: DENY`、`Content-Security-Policy: frame-ancestors 'none'`），API 响应 SHALL 禁止缓存。

#### Scenario: 其他网站借手机身份发请求（安全）
- **WHEN** 手机上打开的其他网站向 `https://<这台 Mac>.ts.net/api/jobs` 提交任务（Origin 为该网站）
- **THEN** 返回 403 `FORBIDDEN`，不创建任务

#### Scenario: 同域名不同端口（安全）
- **WHEN** 远程写请求的 Origin 为 `https://<这台 Mac>.ts.net:8443`
- **THEN** 返回 403 `FORBIDDEN`

#### Scenario: 没有 Origin（安全）
- **WHEN** 远程写请求既没有 Origin，也没有 `Sec-Fetch-Site: same-origin`
- **THEN** 返回 403 `FORBIDDEN`

#### Scenario: 远程端口的 Host 不对（安全）
- **WHEN** 远程端口收到 Host 为 `localhost` 或其他域名的请求
- **THEN** 返回 400

#### Scenario: 被嵌入页面（安全）
- **WHEN** 其他网站用 iframe 嵌入 VidLens 页面
- **THEN** 响应头禁止嵌入，浏览器不显示该页面

### Requirement: 远程访问开关
系统 SHALL 提供 macOS 脚本 `scripts/service/remote-access.sh on|off|status`：
- `on` 从本机 Tailscale 读取设备域名与当前登录账号，严格校验后写入配置文件（只改 `VIDLENS_REMOTE_PORT`、`VIDLENS_REMOTE_HOST`、`VIDLENS_REMOTE_USERS`，保留其他内容、已有的允许账号与 600 权限，原子写入）。
- `on` 仅在 Tailscale Serve 的 HTTPS 443 空闲或已指向本服务时，设置 `tailscale serve --bg` 转发到远程端口，并重启服务。
- `off` 仅撤销指向本服务的转发，删除这三项并重启服务。

脚本 SHALL NOT 启用 Tailscale Funnel，SHALL NOT 重置用户的其他 Serve 配置。

#### Scenario: 开启
- **WHEN** 用户已安装并登录 Tailscale、已启用 HTTPS 证书，执行 `remote-access.sh on`
- **THEN** 配置文件新增三项且其他内容不变、权限仍为 600，`tailscale serve status` 显示 443 转发到远程端口，脚本打印手机上要打开的网址

#### Scenario: 未安装、未登录或未启用证书
- **WHEN** 找不到 Tailscale 命令行、Tailscale 未处于运行状态，或 HTTPS 证书未启用
- **THEN** 脚本给出对应的处理办法并以非 0 退出，配置文件与 Serve 配置不变

#### Scenario: 443 已被占用
- **WHEN** Tailscale Serve 的 443 已转发到其他服务
- **THEN** 脚本报错退出，不覆盖原有转发，配置文件不变

#### Scenario: 读到的值不合规（安全）
- **WHEN** Tailscale 返回的域名或账号含有 `$(`、引号、空白或换行
- **THEN** 脚本拒绝写入并以非 0 退出

#### Scenario: 不开启公网（安全）
- **WHEN** 执行 `on`、`off` 或 `status`
- **THEN** 脚本从不调用 `tailscale funnel` 的开启命令或 `tailscale serve reset`；`status` 显示 Funnel 未开启

#### Scenario: 关闭
- **WHEN** 执行 `remote-access.sh off`
- **THEN** 指向本服务的转发被撤销，其他 Serve 配置不变，配置文件中三项被删除，服务重启后只监听本机端口

### Requirement: 远程访问状态
健康检查 SHALL 包含 `remote: {enabled, url, error}`；本机网页 SHALL 显示远程访问是否开启、手机上要打开的网址，或无法开启的原因。

#### Scenario: 查看状态
- **WHEN** 已开启远程访问，用户在本机打开网页
- **THEN** 健康提示区显示「远程访问已开启：https://<这台 Mac>.ts.net」
