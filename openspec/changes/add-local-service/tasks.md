## 1. 实现

- [x] 1.1 新增 `scripts/service/install-service.sh`（install / uninstall / restart / status / logs），bootstrap 更新克隆失败时继续启动
- [x] 1.2 env 配置文件模板（600，不覆盖已有）；plist 中不含任何密钥
- [x] 1.3 README 增加「常驻运行」一节，凭据说明 `ant auth login` 在前、`ANTHROPIC_API_KEY` 在后

## 2. 验证

- [x] 2.1 `bash -n`、`shellcheck`（如可用）、`plutil -lint` 通过
- [x] 2.2 本机安装：服务启动、`/api/health` 正常；结束进程后自动重启；重复安装不覆盖 env；用户工作目录不变
- [x] 2.3 断网（或无效远程）时 bootstrap 仍能启动
- [x] 2.4 独立审查（Reviewer ≠ Implementer）
