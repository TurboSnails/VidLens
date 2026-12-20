模式：标准。理由：新增一个外部依赖（OpenCC），按项目规则需要设计说明适配层与测试方式；改动本身只在转写阶段，不改接口与数据格式。一句话目标：中文转写（语音识别与字幕）统一输出简体字。

## Why

faster-whisper 的 `small` 模型对部分中文语音输出繁体字（实测 12.5 分钟访谈：整段繁体）。报告附录、要点引用和送给模型的转写都随之是繁体，和报告其他部分（简体）不一致，用户读起来也不顺。平台字幕也可能只有繁体轨（`zh-Hant`）。

同一段音频对比两种做法（字数与一致度去掉标点后计算，参照为 `large-v3-turbo` 的转写转简体）：

| 做法 | 字数 | 与参照一致度 | 残留繁体字 |
| --- | --- | --- | --- |
| 识别后用 OpenCC `t2s` 转简体（采用） | 3096 | 0.950 | 0 |
| 识别时加简体提示词「以下是普通话的句子。」 | 3077 | 0.933 | 60 |

提示词方案会漏句（如「結果他如果有對自己有企圖心……」整句缺失），且仍有残留繁体，不可靠。

## What Changes

- 新增依赖 `opencc`（官方 Python 包，Apache-2.0，有 macOS arm64 与 Linux 预编译包）。
- 新模块 `src/vidlens/media/chinese.py`：`to_simplified(text)`，用 OpenCC `t2s` 只做字形转换。
- 转写语言为中文（`zh`、`zh-*`、`yue`）时，语音识别和字幕的每段文本都转成简体；其他语言不动。
- 转写记录的语言代码不变（仍记录来源语言，如 `zh-Hant`）。

## 明确不做

- 不做词汇转换（如「軟體」→「软件」）：`t2s` 只换字形，不改说话人的用词。
- 不新增配置项，不提供保留繁体的开关。
- 不加标点（提示词方案附带的标点不是本次目标）。
- 不改已经生成的旧任务。

## Impact

- 依赖：`pyproject.toml`、`uv.lock`。
- 代码：新增 `src/vidlens/media/chinese.py`；修改 `src/vidlens/media/transcribe.py`。
- 测试：`tests/media/test_chinese.py`、`tests/media/test_transcribe.py`。
- 规范：`transcription` 新增「中文统一为简体」。
