模式：标准。理由：这是一个新功能。它要改上传校验、任务流水线（跳过截图）、分析请求、文档和网页，还新增一个配置项，并且要修改两个契约文件 `models.py` 和 `config.py`。它不涉及账号、支付、数据迁移，也不引入新依赖，所以不升到严格模式。一句话目标：用户可以上传播客、会议录音这类音频文件，得到和视频一样的分析文档，只是没有截图。

> 澄清结论（用户已于 2026-12-19 确认）：
> - 音频单独设时长上限，默认 2 小时，可配置。
> - 视频的上限保持 30 分钟不变。

## Why

用户想分析播客、会议录音等纯音频内容。在 2026-12-19 的实测中：

- faster-whisper 可以直接转写音频。用 `small` 模型转一段 3 分 50 秒的中文音频，耗时 39 秒，大约是实时的 6 倍。
- 但现在的上传只收视频扩展名。即便放行音频，截图这一步也会失败（「所有帧截图均失败」），整个任务随之失败。
- 带专辑封面的 mp3，ffprobe 会报告一条 `attached_pic` 视频流。不特殊处理的话，它会被当成视频去截图。

## What Changes

- 上传区接受这些音频格式：mp3、m4a、wav、aac、flac、ogg、opus。
- 上传后按文件内容判断走哪条流程：
  - 有真实画面（不算封面图），走视频流程。
  - 只有音轨，走音频流程。
  - 两者都没有，拒绝。
- 音频的时长上限单独配置：`VIDLENS_MAX_AUDIO_DURATION`，默认 7200 秒。视频仍然沿用 `VIDLENS_MAX_DURATION`，默认 1800 秒。
- 音频任务跳过截图步骤，界面上显示「音频文件，无需截图」。
- 分析请求会告诉模型这是纯音频，只依据转写来分析，`frame_ids` 一律留空。
- 音频里如果没有识别到语音，就在调用模型之前失败，提示「没有识别到语音，无法分析」，不再白白调用一次模型。
- 文档头部的平台显示为「本地文件（音频）」，文档中没有截图。
- 网页上传区的文案、`/api/health` 返回的格式列表和 README 都同步更新。

## Capabilities

### New Capabilities

无

### Modified Capabilities

- `local-upload`：修改「上传校验」，改为按内容判断视频还是音频，并分别检查时长上限；新增「上传音频文件创建任务」。
- `keyframe-extraction`：新增「音频任务跳过截图」。
- `content-analysis`：新增「纯音频分析」。
- `report-generation`：新增「音频文档」。

## Impact

- 契约文件（由 Orchestrator 修改）：
  - `models.py`：`VideoMeta` 新增 `audio_only: bool = False`。
  - `config.py`：新增 `max_audio_duration_s` 及对应环境变量。
- 代码：
  - `sources/local.py`：新增探测函数和格式白名单。
  - `api/app.py`：上传校验。
  - `jobs/manager.py`：`submit_upload`。
  - `jobs/pipeline.py`：跳过截图，无语音时提前失败。
  - `analysis/prompt.py`。
  - `report/markdown.py`。
  - `web/static/*`。
  - `README.md`。
- API：
  - 不新增端点，也不新增错误码。
  - `/api/health` 的 `upload_extensions` 会多出音频格式，并新增 `max_audio_duration_s` 字段。
- 兼容性：
  - 老任务的 `meta.json` 没有 `audio_only` 字段，按默认值 `False` 处理，行为不变。

## 明确不做

- 不支持播客平台链接（小宇宙、Apple Podcasts 等）、微信语音（amr / silk）和 m4b 有声书章节。
- 不做说话人分离，也不做会议纪要模板。音频文档仍按「项目型 / 内容型」两种结构生成。
- 视频的时长上限不变；不改变链接任务的任何行为。
