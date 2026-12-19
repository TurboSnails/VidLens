# 任务：add-audio-upload

## 1. 契约

- [x] 1.1 [infra] 契约改动（D1）：`VideoMeta.audio_only`，`Settings.max_audio_duration_s`，环境变量 `VIDLENS_MAX_AUDIO_DURATION`。
  - 文件：`models.py`、`config.py`、`tests/test_contracts.py`。
  - 验收：契约测试通过。
  - 依赖：无。Owner：Orchestrator。

## 2. 后端（同一 Implementer 串行）

- [x] 2.1 [backend] 最窄端到端路径：探测与上传。
  - 内容：`probe_media`、格式白名单（D2），上传校验与 `submit_upload`（D3），health 返回值。
  - 文件：`sources/local.py`、`api/app.py`、`jobs/manager.py` 及对应测试。
  - 验收：
    - local-upload 增量规范的全部场景都有测试。
    - 用真实 ffmpeg 生成的 mp3（含封面版本）调 `probe_media`，结果符合预期。
  - 依赖：1.1。
- [x] 2.2 [backend] 流水线：音频任务跳过截图，无语音时在调用模型前失败（D4）。
  - 文件：`jobs/pipeline.py`、`tests/jobs/`。
  - 验收：keyframe-extraction 的场景和 content-analysis「音频里没有语音」场景都有测试。
  - 依赖：1.1。
- [x] 2.3 [backend] 分析请求的纯音频提示（D5）。
  - 文件：`analysis/prompt.py`、`tests/analysis/`。
  - 验收：「构造音频分析请求」场景有测试；视频任务的请求文本不变。
  - 依赖：1.1。
- [x] 2.4 [backend] 文档头部（D6）。
  - 文件：`report/markdown.py`、`tests/report/`。
  - 验收：「音频文档头部」场景有测试。
  - 依赖：1.1。
- [x] 2.5 [backend] 网页与 README（D7）。
  - 验收：`node --check` 通过。
  - 依赖：2.1。

## 3. 验证

- [x] 3.1 [infra] 门禁：ruff、format、mypy strict、pytest、`node --check`、`openspec validate`。
  - 依赖：2.x。
- [x] 3.2 [web] 浏览器验收。
  - 内容：
    - 上传中文 mp3，确认任务一路跑到 AI 分析阶段；有凭据时跑完。
    - 上传带封面的 mp3，确认按音频处理。
    - 上传伪装成 mp3 的文本文件，确认被拒。
  - 证据：截图存 `evidence/`。
  - 依赖：3.1。
- [ ] 3.3 [infra] CI（push 与 PR）通过。
  - 依赖：3.1。
- [x] 3.4 [infra] 独立审查：Reviewer 不能是 Implementer，按 Spec 和 Standards 两个方面审查；有问题修复后复审，最后写 `verification.md`。
  - 依赖：3.2。
