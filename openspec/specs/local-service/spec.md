# local-service Specification

## Purpose
让 VidLens 在用户的 Mac 上作为登录后自动运行、崩溃自动重启的常驻服务，始终运行最新 main，且不影响用户的仓库工作目录；任务数据与凭据安全地保存在本机。

## Requirements

### Requirement: 本机常驻服务
系统 SHALL 提供在用户 Mac 上把 VidLens 安装为登录后自动运行的服务的脚本：服务在独立的 main 克隆中运行，每次启动前尝试更新到最新 origin/main，进程异常退出后 SHALL 自动重启。服务 SHALL NOT 修改用户的仓库工作目录或当前分支。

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

### Requirement: 常驻服务的数据与凭据
常驻服务的任务数据 SHALL 存放在代码克隆之外，更新代码不删除历史任务。服务 SHALL 能使用 `ant auth login` 保存的登录信息；用户改用 API key 时，key SHALL 只存放在权限为 600 的本机配置文件中，SHALL NOT 写入仓库或 launchd 配置文件。安装脚本 SHALL NOT 覆盖已有的配置文件。

#### Scenario: 使用 ant 登录信息
- **WHEN** 用户已执行 `ant auth login` 且未设置 API key
- **THEN** 常驻服务的健康检查显示已配置凭据，分析阶段能调用 Claude

#### Scenario: 重新安装
- **WHEN** 用户已在配置文件中写入 API key 后再次执行安装
- **THEN** 配置文件内容保持不变

#### Scenario: 更新代码后保留任务
- **WHEN** 服务重启并更新到新的 origin/main
- **THEN** 之前的任务与报告仍在任务列表中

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

### Requirement: 运行日志
服务 SHALL 把自身日志输出到标准错误，每行带本机时间、级别与来源模块。每个任务 SHALL 记录：开始（任务 ID、平台、分析模型）、各阶段结束与耗时、最终状态与总耗时；失败时 SHALL 记录错误码与说明。日志 SHALL NOT 包含凭据、视频链接、可还原链接的视频编号、标题、转写内容、提示词或图片数据。第三方库 SHALL NOT 输出 INFO 及以下日志；其警告与错误 SHALL 使用同样的格式与脱敏规则。网页轮询的成功读取请求 SHALL NOT 写入访问日志；失败的请求与写操作 SHALL 照常记录。

#### Scenario: 任务成功
- **WHEN** 一个任务从提交到完成
- **THEN** 日志中能按任务 ID 找到开始、各阶段耗时与完成记录，每行带时间

#### Scenario: 任务失败
- **WHEN** 任务在分析阶段失败
- **THEN** 日志中有该任务的 ID、失败阶段、错误码与说明

#### Scenario: 页面长时间打开
- **WHEN** 网页持续轮询任务列表与任务详情，且请求都成功
- **THEN** 访问日志不因此增长；同期的提交、取消请求仍有记录

#### Scenario: 敏感信息不进日志（安全）
- **WHEN** 使用 Gemini 分析一个标题和链接已知的视频
- **THEN** 日志中不出现 API key、视频链接、标题与转写文字

#### Scenario: 下载失败的说明（安全）
- **WHEN** yt-dlp 返回 `ERROR: [twitter] 1234567890: Unable to download…`
- **THEN** 日志保留平台与失败原因，编号被替换为占位；按任务 ID 仍可查到原任务

### Requirement: 数据目录独占
同一数据目录同一时间 SHALL 只由一个 VidLens 服务使用。服务启动时 SHALL 先取得数据目录的独占权，再恢复中断任务或清理残留文件；数据目录已被占用时 SHALL 用中文说明原因并以非零状态退出，SHALL NOT 改动其中的任务与文件。占用它的进程以任何方式结束后（含被强制结束），SHALL 无需手动清理即可再次启动。停止服务时，等待未完成请求的时间 SHALL 有上限，避免旧进程长时间占用数据目录。

#### Scenario: 重复启动
- **WHEN** 一个服务正在运行任务，用户对同一数据目录再启动一个服务（端口相同或不同）
- **THEN** 新进程提示数据目录正在使用并退出；原服务的任务继续运行，状态不变

#### Scenario: 上一个进程被强制结束
- **WHEN** 服务被 `kill -9` 结束后重新启动
- **THEN** 正常启动，中断的任务被标记为 `failed`，错误码 `INTERRUPTED`，可以重试

#### Scenario: 重启时有未完成的请求
- **WHEN** 重启服务时，还有没发完的上传或没断开的连接
- **THEN** 旧进程在数秒内退出，新进程能正常启动

#### Scenario: 数据目录不同
- **WHEN** 两个服务使用不同的数据目录与端口
- **THEN** 两个服务都能正常运行
