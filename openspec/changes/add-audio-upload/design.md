# 设计：add-audio-upload

## 背景与实测（2026-12-19，用户 Mac）

| 实测项 | 结果 |
| --- | --- |
| `MediaTranscriber` 直接转写 mp3（`tiny` 模型） | 成功，source 为 `asr`、语言 `zh`，中文识别正确 |
| `MediaTranscriber` 转写 230 秒 mp3（`small` 模型，默认配置） | 耗时 39.3 秒，约 6 倍实时；按此推算 2 小时音频约 20 分钟 |
| `FfmpegFrameExtractor` 处理 mp3 | 每一帧都报 `FRAMES_FAILED`，最后「所有帧截图均失败」，导致任务失败 |
| `probe_video` 处理 mp3 | `(False, 7.36)`，即没有视频流，但能读出时长 |
| 内嵌封面的 mp3 用 ffprobe 查看 | 出现一条 `video mjpeg` 流，`disposition.attached_pic=1` |
| 分析请求在没有截图时 | 已有兜底文本「本次没有提供截图」，但措辞仍是「视频」，且转写为空时会提示「请仅依据画面判断」，这对音频不成立 |

## D1 契约改动（Orchestrator）

- `models.py`：`VideoMeta` 新增 `audio_only: bool = False`。它写在 `meta.json` 中，供流水线、分析请求、文档和网页使用。老数据没有这个字段时取默认值，行为不变。
- `config.py`：新增 `max_audio_duration_s: int = 7200`，对应环境变量 `VIDLENS_MAX_AUDIO_DURATION`（单位秒），命名风格与现有的 `VIDLENS_MAX_DURATION` 一致。
- `DownloadedMedia.video_path` 的字段名不改，语义扩展为「媒体文件路径」，在注释中写明。这样做是为了避免牵动所有阶段。

## D2 探测与分类（`sources/local.py`）

- 新增 `MediaProbe(has_video: bool, has_audio: bool, duration_s: float | None)` 和 `probe_media(path) -> MediaProbe`。
- `has_video` 只统计 `codec_type == "video"` 且 `disposition.attached_pic != 1` 的流。
- 解析失败、ffprobe 不可用、超时，一律返回全假。
- 格式白名单：
  - `VIDEO_EXTENSIONS` = 原有 6 种。
  - `AUDIO_EXTENSIONS` = mp3、m4a、wav、aac、flac、ogg、opus。
  - `UPLOAD_EXTENSIONS` = 两者的并集。
- 旧的 `probe_video` 与 `FfprobeFn` 改为基于 `probe_media`，同样排除封面图。

| 探测结果 | 类型 | 时长上限 | 失败说明 |
| --- | --- | --- | --- |
| `has_video` 为真 | 视频 | `max_duration_s` | 「视频时长（x）超过上限（y），无法处理」 |
| `has_video` 为假且 `has_audio` 为真 | 音频 | `max_audio_duration_s` | 「音频时长（x）超过上限（y），无法处理」 |
| 两者都为假 | 拒绝 | — | `UNSUPPORTED_FILE`「无法识别为视频或音频，请确认文件格式正确后重新上传」 |

判断类型只看内容，不看扩展名。这样只有音轨的 `.mp4` 会按音频处理，含视频流的 `.ogg` 会按视频处理。

## D3 上传与任务（`api/app.py`、`jobs/manager.py`）

- `upload_video` 改为调用 `probe_media`，按 D2 的表格校验。`submit_upload` 接收 `MediaProbe`。
- `meta.audio_only = not probe.has_video`。
- `LocalFileSource.download` 是兜底路径，在 upload 目录中查找文件时改用 `UPLOAD_EXTENSIONS`。
- `/api/health` 的返回值：
  - `upload_extensions` 改为并集，排好序。
  - 新增 `max_audio_duration_s`。

## D4 流水线（`jobs/pipeline.py`）

- 当 `meta.audio_only` 为真时，跳过截图：
  - 不提交截图任务，`frames_progress=1.0`，截图列表为 `[]`，`frames.json` 写入 `[]`。
  - 进度说明改为「正在转写音频…」。阶段结束时的说明为「转写完成（音频文件，无需截图）」。
  - `EXTRACTING_FRAMES` 阶段照常记录开始和结束时间。
- 转写完成后，如果 `meta.audio_only` 为真且转写里一段语音都没有，抛出 `VidLensError(TRANSCRIBE_FAILED, "音频里没有识别到语音，无法分析")`。这一步发生在调用模型之前。
- 视频任务的流程一行不改。

## D5 分析请求（`analysis/prompt.py`）

只改提示文本，不改 SDK 调用、模型参数和输出 schema。当 `meta.audio_only` 为真时：

- 任务说明改为「请分析以下音频内容（纯音频，没有画面），根据转写文本填写结构化分析报告。」
- 元数据标题改为「## 音频信息」，并增加一行「- **媒体**：纯音频（没有画面）」。
- 截图块改为「## 截图\n这是一段纯音频，没有截图。」
- 输出要求改为「本次没有截图：所有 frame_ids 必须为空数组。」
- 视频任务的提示文本保持原样。

## D6 文档（`report/markdown.py`）

- 当 `audio_only` 为真时，头部平台显示为「本地文件（音频）」，标题兜底改为「未命名音频」。
- 截图列表为空时，本来就不会出现图片和「其他截图」一节，这次不需要改。

## D7 网页（`web/static`）

- 上传区文案：
  - 「拖入视频或音频文件，或选择文件」
  - `accept` 改为 `video/*,audio/*,` 加上全部扩展名
  - 标语改为「上传本地视频或音频文件」
- `UNSUPPORTED_FILE` 的提示改为「不支持该文件格式，请上传视频或音频文件」。
- 任务的平台标签在 `meta.audio_only` 为真时显示「本地文件（音频）」。

## D8 错误码表（不新增错误码）

| 情况 | 错误码 | HTTP |
| --- | --- | --- |
| 扩展名不在白名单 | `UNSUPPORTED_FILE` | 400 |
| 内容既不是视频也不是音频 | `UNSUPPORTED_FILE` | 400 |
| 视频超过视频上限，或音频超过音频上限 | `VIDEO_TOO_LONG`（沿用原有错误码，说明中写明是「音频时长」） | 400 |
| 音频里没有语音 | `TRANSCRIBE_FAILED` | 任务失败 |

向后兼容与回滚：

- 老任务没有 `audio_only` 字段，按视频处理。
- 回滚到旧版本后，已创建的音频任务仍能打开查看，因为 pydantic 会忽略多出的字段；但重试会在截图阶段失败。
- 带封面的视频容器（如 mp4 内嵌封面）此前会被算作「有视频」。改动后只有含真实视频流才算视频，带真实画面的视频不受影响。

## D9 测试替身

- `probe_media`：monkeypatch `subprocess.run`，返回构造好的 ffprobe JSON，覆盖这几种情况：封面图、纯音频、视频、空结果、坏 JSON、ffprobe 不存在。另外用真实 ffmpeg 生成的小文件，跑一个带 `slow` 标记的集成测试（视本机条件决定）。
- 上传 API：沿用现有测试中注入 `probe_video` 的方式，改为注入 `probe_media`；覆盖音频成功、音频超长、90 分钟音频允许、伪装音频四种情况。
- 流水线：用假的截图器断言音频任务不会调用它；断言无语音时抛出 `TRANSCRIBE_FAILED`，且假分析器没有被调用。
- 分析请求与文档：用纯函数断言文本内容。

## D10 安全

- 上传文件路径、文件名清洗、大小限制都沿用现有实现，这次没有改。
- 文件类型以 ffprobe 读出的内容为准，扩展名只用于白名单预检。伪装文件会被拒绝，已接收的数据会被删除。
- 音频不会生成截图，也不会额外调用任何外部程序。

## 审查结论（④ 轻审，Orchestrator）

- API 契约：没有新端点和新错误码；health 只增加了字段。通过。
- 数据模型：`audio_only` 有默认值，不需要迁移。通过。
- 安全：见 D10。通过。
- 兼容与回滚：见 D8。通过。
- 风险：2 小时音频转写约 20 分钟，在此期间串行队列被占用。用户已经接受 2 小时这个上限；进度条会显示转写进度。接受。
