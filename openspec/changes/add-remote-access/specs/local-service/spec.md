## MODIFIED Requirements

### Requirement: 本机常驻服务
系统 SHALL 提供在用户 Mac 上把 VidLens 安装为登录后自动运行的服务的脚本：服务在独立的 main 克隆中运行，每次启动前尝试更新到最新 origin/main，进程异常退出后 SHALL 自动重启。服务 SHALL NOT 修改用户的仓库工作目录或当前分支。已开启远程访问（配置了 `VIDLENS_REMOTE_USERS`）时，服务运行期间 SHALL 在接电源时阻止系统睡眠（`caffeinate -s`），服务退出时解除；用电池时与未开启远程访问时 SHALL NOT 阻止睡眠。

#### Scenario: 登录后自动可用
- **WHEN** 已安装服务的用户登录 Mac
- **THEN** 无需打开终端，`http://127.0.0.1:8765` 即可访问

#### Scenario: 进程异常退出
- **WHEN** 服务进程崩溃或被结束
- **THEN** launchd 在节流间隔后自动重新启动服务

#### Scenario: 启动时无法更新代码
- **WHEN** 启动时拉取 origin/main 失败（如断网）
- **THEN** 记录日志，并用克隆中已有的代码照常启动服务

#### Scenario: 不影响用户工作区
- **WHEN** 用户的仓库工作目录处于其他分支或有未提交改动
- **THEN** 服务只使用自己的克隆，用户工作目录不变

#### Scenario: 远程访问时接电源不睡眠
- **WHEN** 已开启远程访问，Mac 接着电源，常驻服务在运行
- **THEN** 系统存在阻止睡眠的断言（`pmset -g assertions` 中的 `PreventSystemSleep` 来自 caffeinate），屏幕照常熄灭

#### Scenario: 用电池或未开启远程访问
- **WHEN** 未开启远程访问，或 Mac 使用电池
- **THEN** 服务不阻止系统睡眠（未开启时不启动 caffeinate；caffeinate 以 `-s` 运行，用电池时断言不生效）

#### Scenario: 服务停止解除防睡眠
- **WHEN** 常驻服务停止
- **THEN** caffeinate 随之退出，阻止睡眠的断言消失
