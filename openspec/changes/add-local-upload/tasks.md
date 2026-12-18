## 1. 契约（Orchestrator）

- [x] 1.1 [infra] `models.py` 增 `Platform.LOCAL` 与显示名；`errors.py` 增 `UNSUPPORTED_FILE`、`FILE_TOO_LARGE`、`INSUFFICIENT_STORAGE`；`config.py` 增 `max_upload_mb`；验收：`tests/test_contracts.py` 补用例并通过。

## 2. 后端（Implementer）

- [x] 2.1 [backend] `sources/local.py`：`LocalFileSource`、显示名清洗、上传校验与 ffprobe 探测（视频流、时长）；验收：单测覆盖白名单、伪装文件、超时长、文件名含路径 / 控制字符 / 过长。
- [x] 2.2 [backend] `sources/routing.py`：`RoutingSource` 按平台分派；`wiring.py` 装配；验收：单测 + `test_wiring.py`。
- [x] 2.3 [backend] `JobManager.submit_upload` 与暂存目录清理（启动时）；`JobStore` 支持创建上传任务；验收：单测——提交后 `meta.json`/`media.json` 已写、任务入队并跑完；失败任务重试复用上传文件；完成后副本删除。
- [x] 2.4 [backend] `POST /api/uploads`：头部预检、流式写入与累计限额、断开清理、ffprobe 校验、错误码映射；`/api/health` 增上限字段；验收：API 测试覆盖 201、400×3、403、413（声明超限与累计超限）、507、断开后无残留、文件名路径穿越。
- [x] 2.5 [backend] `report/markdown.py`、`analysis/prompt.py` 对本地文件显示来源文件；验收：渲染测试。

## 3. 前端（Implementer）

- [x] 3.1 [web] 上传区：拖放 + 选择文件、预检、进度条、取消、错误显示、成功后打开任务；任务列表与详情对本地文件显示文件名；验收：`node --check` 通过 + 浏览器验收（3.2）。

## 4. 验证（Orchestrator + Verifier + Reviewer）

- [x] 4.1 [infra] 门禁：ruff、format、mypy strict、pytest、node --check；CI 通过。
- [x] 4.2 [web] 浏览器验收：拖放真实视频跑到分析阶段（有凭据时跑完）、上传 mp3 被拒、上传中取消、文档头部显示来源文件；截图存 `evidence/`。
- [ ] 4.3 [infra] 独立 Reviewer（≠ Implementer）按 Standards 与 Spec 两轴审查，问题修复后复审；`verification.md`；README 补上传说明。
