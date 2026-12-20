# 验证报告：simplified-chinese-transcript

## 方案对比（12.5 分钟中文访谈，`small` 批量识别）

去掉标点后计算；参照为 `large-v3-turbo` 的转写经 OpenCC 转简体。

| 做法 | 字数 | 与参照一致度 | 残留繁体字 |
| --- | --- | --- | --- |
| 识别后 OpenCC `t2s`（采用） | 3096 | 0.950 | 0 |
| 简体提示词「以下是普通话的句子。」 | 3077 | 0.933 | 60（且漏句） |

英文音频加同样的提示词仍识别为 `en`，但中文效果不可靠，故不采用。

## 本地门禁

| 命令 | 结果 |
| --- | --- |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 189 files already formatted |
| `uv run mypy src` | no issues found in 43 source files |
| `uv run pytest -q` | 673 passed, 6 deselected |
| `openspec validate simplified-chinese-transcript --strict` | valid |

## 场景覆盖

| 场景 | 测试 |
| --- | --- |
| 语音识别输出繁体 | `tests/media/test_transcribe.py::TestSimplifiedChinese::test_asr_traditional_converted`、`tests/media/test_chinese.py::test_traditional_to_simplified` |
| 繁体字幕 | `TestSimplifiedChinese::test_traditional_subtitle_converted`（语言仍记录 `zh-Hant`） |
| 非中文不转换 | `TestSimplifiedChinese::test_non_chinese_unchanged`、`test_is_chinese` |
| 转写文本中的标记不被解释（安全） | `test_chinese.py::test_markup_kept_as_text` |
| 转换出错 | `test_conversion_error_returns_original`、`test_init_failure_logged_once` |

只换字形不换词汇：`test_only_glyphs_not_vocabulary`（「軟體」→「软体」）。

## 依赖

`opencc` 1.4.2，Apache-2.0。`uv.lock` 含 macOS arm64 / x86_64、Linux x86_64 / aarch64 的 cp312、cp313 预编译包。mypy 对 `opencc.*` 忽略缺失类型。

## 端到端（临时实例，端口 8766）

上传 12.5 分钟中文音频（Codex 分析），任务 `done`：
- 转写 37.1 秒（提速后的基线 38.9 秒，转换不增加可感知耗时）。
- 321 段、3108 字，残留繁体字 0；语言记录 `zh`。
- 报告附录为简体：`[00:14] 你要设定好你自己的感觉跟目标`。

## 独立审查

审查者（sonnet，与实现者不同）读了 opencc 源码，结论：修改后通过。处理情况：

- should-fix：OpenCC 初始化失败时每段重试并打印完整堆栈（321 段即 321 条）→ 加失败标记，只记录一次、之后直接返回原文；新增 `test_init_failure_logged_once`。
- nit：每次调用都持锁 → 加锁外快速路径。
- nit：不识别 `zh_TW` 这类下划线写法 → 已支持并加入测试。

## CI

PR #30，提交 `179f6fe`：ci pull_request 50608711273、canary pull_request 50608711250、ci push 50608695695，全部成功（ci 的 ubuntu-latest / macos-latest check，canary 的 ubuntu-latest / macos-latest，均一次通过）。合并为 `77dc67c`。
