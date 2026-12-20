## Context

`MediaTranscriber.transcribe` 先尝试字幕（`_try_subtitles`），再做语音识别（`_run_asr`），两条路径都返回 `Transcript(source, language, segments)`。语言代码：字幕取自文件名（如 `video.zh-Hant.vtt` → `zh-Hant`），语音识别取自 faster-whisper 检测结果（如 `zh`）。

## Decisions

### D1 用 OpenCC `t2s`，识别后转换

- 理由见 proposal 的对比：转换是确定性的，不影响识别本身；提示词方案会漏句，且残留繁体。
- 只用 `t2s`（字形），不用 `tw2sp` / `hk2s`（会改词汇），保持说话人原话。
- 备选 `opencc-python-reimplemented`（纯 Python）：最后发布于 2023 年，维护不活跃，否决。

### D2 适配层 `media/chinese.py`

```python
def is_chinese(language: str | None) -> bool   # zh、zh-*、yue（大小写不敏感）
def to_simplified(text: str) -> str            # OpenCC("t2s")，懒加载、模块级缓存
```

- 转换器懒加载：只有遇到中文转写才导入 `opencc`，其他路径不受影响。
- `OpenCC` 对象创建后只读，`convert` 可在多线程中调用；仍用锁保护首次创建。
- 转换失败（理论上只会在依赖缺失或数据文件损坏时发生）时记录警告并返回原文：繁体总比转写失败好。

### D3 接入点

`MediaTranscriber` 在两条路径返回前统一处理：`language` 为中文时，对每段 `text` 调用 `to_simplified`。语言代码保持不变。

### D4 mypy

`opencc` 没有类型信息，加入 `[[tool.mypy.overrides]] ignore_missing_imports`，与 `yt_dlp`、`faster_whisper` 相同。

## 错误与兼容

| 情形 | 行为 |
| --- | --- |
| 中文转写 | 每段转简体，语言代码不变 |
| 非中文转写 | 不变 |
| OpenCC 转换异常 | 记录警告，返回原文，任务继续 |

- 无 API、错误码、数据格式变化；旧任务的转写文件不变，重试会重新转写才会转换（复用已有 `transcript.json` 的重试不转换）。
- 回滚：还原提交、移除依赖。

## 测试方式

- `opencc` 是离线、确定性的小依赖，单元测试直接用真实库（不做替身）。
- `MediaTranscriber` 测试沿用假识别器，断言中文分段被转成简体、英文不变、`zh-Hant` 字幕被转换。
- 转换异常：monkeypatch 转换器抛错，断言返回原文。
