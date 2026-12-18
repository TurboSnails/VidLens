## Context

现有流水线：`parse_input` → `Job(url, platform)` → Pipeline 按阶段调用 `VideoSource.resolve / download`（目前只有 `YtDlpSource`），已有 `meta.json` / `media.json` 时跳过对应阶段（重试复用）。上传任务要复用这条流水线，只替换「来源」。

## Goals / Non-Goals

- Goals：上传 → 校验 → 任务，后续阶段零改动；大文件不进内存；无新依赖；为抖音等后续来源留好路由。
- Non-Goals：纯音频、批量、断点续传（见 proposal「明确不做」）。

## Decisions

### D1 传输：原始字节流，不用 multipart
`POST /api/uploads`，请求体即文件内容（`Content-Type: application/octet-stream`），原始文件名放在 `X-Filename` 头（UTF-8 百分号编码）。服务端 `async for chunk in request.stream()` 边收边写。
- 理由：FastAPI 的 `UploadFile` 需要新依赖 `python-multipart`，且先整体落到临时文件再交给我们，超限只能事后发现；原始流可以累计计数立即中止，前端 `XMLHttpRequest.upload.onprogress` 照样有进度。
- 备选：multipart（多一个依赖、两次写盘）；分片上传（复杂度不值得，本机传输很快）。

### D2 流程与暂存
1. 校验请求头：扩展名白名单（来自 `X-Filename`）、`Content-Length` ≤ 上限、可用磁盘空间 ≥ 声明大小 + 64 MB。
2. 流式写入 `<data>/uploads/<uuid>.part`（文件名由系统生成），累计超限即中止并删除。
3. 接收完成后 ffprobe：必须有视频流；读出时长并检查上限。
4. `JobManager.submit_upload(display_name, staged_path, probe)`：建任务 → 把暂存文件移动到 `jobs/<id>/upload/source.<ext>` → 写好 `meta.json`（标题=显示名去扩展名、时长、平台 local）与 `media.json` → 入队。
5. 任一步失败删除暂存文件；客户端断开时（`ClientDisconnect`）同样删除。服务启动时清空 `uploads/` 残留。
- 预写 `meta.json`/`media.json` 让流水线的解析、下载阶段直接走「复用」分支，后续阶段零改动；ffprobe 只做一次。

### D3 来源路由与 `LocalFileSource`
新增 `RoutingSource`（按 `Platform` 分派，实现 `VideoSource`）：YouTube / X → `YtDlpSource`，LOCAL → `LocalFileSource`。装配在 `wiring.py`。
`LocalFileSource` 是兜底：正常情况下流水线不会调用它（meta/media 已预写）；若 `media.json` 指向的文件被删，`download` 返回中文错误「上传的文件已不存在，请重新上传」，而不是落到 yt-dlp。

### D4 模型与契约
- `Platform.LOCAL = "local"`，显示名「本地文件」；不加入 `SUPPORTED_PLATFORMS`（那是链接解析的白名单）。
- `Job.url` 对上传任务存 `local:<显示文件名>`（不暴露绝对路径），`Job.input` 存显示文件名；`VideoMeta.url` 同值。
- 新错误码：`UNSUPPORTED_FILE`（400）、`FILE_TOO_LARGE`（413）、`INSUFFICIENT_STORAGE`（507）；`VIDEO_TOO_LONG` 映射为 400。
- 新配置：`max_upload_mb`（`VIDLENS_MAX_UPLOAD_MB`，默认 2048）。

### D5 文件名处理
显示名 = 取路径最后一段 → 去控制字符 → 截断到 120 字符（保留扩展名）；为空时用「未命名视频」。只用于显示与文档，永不参与拼路径。

### D6 文档与提示词
`markdown.py` 头部：platform 为 LOCAL 时输出「来源文件：<显示名>」代替「原链接」。`timestamp_url` 对非 YouTube 已返回 None，时间戳自然为纯文本。`prompt.py` 中「链接」行同样改为来源文件。

### D7 前端
提交区下方加上传区：虚线框，支持拖放与「选择文件」按钮；选中后立即上传，显示文件名、进度条、「取消」按钮（`xhr.abort()`）；成功后刷新列表并打开该任务详情；失败显示服务端 `error.message`。前端也做扩展名与大小预检（以 `/api/health` 返回的上限为准），但以服务端为准。

### D8 安全
上传是写操作，沿用 Host 白名单与 Origin 校验（跨站 403）。数据只写 `<data>/uploads/` 与任务目录。异步处理函数中的阻塞调用（写盘、ffprobe、移动文件）放进线程池，避免阻塞事件循环。

## API 契约

| 方法 | 路径 | 请求 | 成功 | 失败 |
| --- | --- | --- | --- | --- |
| POST | `/api/uploads` | 头 `X-Filename`、`Content-Length`；体为文件字节 | 201 `Job` | 400 `UNSUPPORTED_FILE` / `VIDEO_TOO_LONG` / `INVALID_INPUT`（缺文件名或空文件）；403 `FORBIDDEN`；413 `FILE_TOO_LARGE`；507 `INSUFFICIENT_STORAGE` |
| GET | `/api/health` | — | 新增字段 `max_upload_mb`、`upload_extensions` | — |

## Risks / Trade-offs

- 不声明 `Content-Length`（分块传输）时只能边收边判断，超限前会写入接近上限的数据；浏览器 XHR 上传文件总会带长度。
- `.part` 残留：启动清理 + 每次失败清理。
- 单工作线程串行处理：上传本身不占工作线程，只有入队后才排队。

## 架构审查结论（轻审，标准模式）

- API 契约：新增一个接口，旧接口不变；`Job` 新增值均有默认，旧任务数据可读。✅
- 数据模型：新 Platform 值只影响新任务。✅
- 安全：大小、类型、路径、跨站四类风险均有对策和场景。✅
- 回滚：revert；已上传任务的数据留在数据目录，不影响旧版本读取以外的功能（旧版本不认识 `local` 平台，读取这类 `job.json` 会失败——回滚时需删除这些任务目录，记入发布说明）。⚠️ 可接受。
- 结论：通过。
