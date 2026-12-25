模式：严格。理由：把只在本机可用的服务开放给其他设备，涉及身份认证与网络暴露面（认证授权类改动），按流程走严格模式：独立架构审查、用户审批设计后再实现。一句话目标：在手机和别的电脑上，通过 Tailscale 安全地使用这台 Mac 上的 VidLens。

## Why

用户希望在手机和其他电脑上也能用 VidLens（提交链接、上传手机里的视频、看报告）。现在服务只监听 `127.0.0.1`，并用 Host 与 Origin 检查拒绝一切非本机访问；页面也没有手机布局。

## 澄清结论（用户已确认）

| 问题 | 结论 |
| --- | --- |
| 访问方式 | Tailscale Serve 转发（tailnet 内可达，自带 HTTPS，不暴露到公网）；服务仍只监听本机 |
| 登录保护 | 只认用户本人的 Tailscale 账号，不另设 VidLens 密码 |
| 睡眠 | 服务运行且接电源时阻止系统睡眠；用电池时照常睡眠 |

## What Changes

- 新增远程端口：服务在 `127.0.0.1:<VIDLENS_REMOTE_PORT>` 上额外监听，Tailscale Serve 只转发到这个端口。
- 远程端口上的每个请求都必须恰好带一个 Tailscale 注入的 `Tailscale-User-Login`，且与 `VIDLENS_REMOTE_USERS` 中某项完全相同，否则 403；校验在最外层，覆盖页面、静态文件与 API，拒绝 websocket。远程配置缺失或不合法、端口被占用时只关闭远程端口，本机端口照常可用。
- Host / Origin 按端口区分：远程端口只认 `VIDLENS_REMOTE_HOST`，写请求要求 Origin 完全等于 `https://<VIDLENS_REMOTE_HOST>`（或无 Origin 时 `Sec-Fetch-Site: same-origin`）；所有响应禁止被嵌入，API 禁止缓存。
- `/api/health` 新增 `remote` 状态，本机网页显示远程访问是否开启与网址。
- 新增脚本 `scripts/service/remote-access.sh on|off|status`：读取 Tailscale 的本机域名与当前账号，严格校验后原子写入配置文件，仅在 443 空闲或已指向本服务时设置 `tailscale serve`，重启服务；从不开启 Funnel、不重置其他 Serve 配置。
- 开启远程访问后，常驻服务用 `caffeinate -s` 在接电源时阻止系统睡眠。
- 网页增加手机布局（窄屏单列、按钮加大、报告图片与表格不超出屏幕）。

## 明确不做

- 不开放到公网（不用 Tailscale Funnel，不监听 `0.0.0.0`）。
- 不做 VidLens 自己的账号、密码或会话。
- 不支持 Windows / Linux 的常驻服务与睡眠控制（远程访问的应用层逻辑与平台无关，只是脚本只写 macOS）。
- 不做手机 App、推送通知、离线使用。
- 不替用户安装或登录 Tailscale（需要用户在 Mac 和手机上自己安装、登录、批准系统扩展）。

## Impact

- 契约：`src/vidlens/config.py`（新增 `remote_port`、`remote_host`、`remote_users`）；`src/vidlens/errors.py` 只改 `FORBIDDEN` 注释（复用该错误码）。
- 代码：`src/vidlens/__main__.py`（双套接字启动）、`src/vidlens/api/app.py`（按端口的 Host/Origin、健康状态）、新增 `src/vidlens/api/remote.py`、`scripts/service/install-service.sh`（bootstrap 增加防睡眠，uninstall 提示）、新增 `scripts/service/remote-access.sh`、`src/vidlens/web/static/styles.css`、`index.html`、`app.js`。
- 规范：新增 `remote-access`；`analysis-jobs` 修改「本机 API」（监听与跨站规则按端口区分）与「网页界面」（手机布局）；`local-service` 修改「本机常驻服务」（远程访问时接电源防睡眠）。
- 兼容：未开启远程访问时行为与现在完全相同；已安装的服务在执行 `remote-access.sh on` 时升级 bootstrap。
- 文档：README 新增「在手机和其他电脑上使用」。
