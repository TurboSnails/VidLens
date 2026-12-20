## 1. 实现

- [x] 1.1 [media] 适配层与依赖（最窄路径）
  - 文件：`pyproject.toml`、`uv.lock`、`src/vidlens/media/chinese.py`、`tests/media/test_chinese.py`。
  - 验收：`to_simplified("你要設定好你自己的感覺跟目標") == "你要设定好你自己的感觉跟目标"`；`is_chinese` 覆盖 `zh`、`zh-Hant`、`ZH-tw`、`yue`、`en`、`None`；标记字符原样保留；转换异常返回原文。mypy 通过。
  - 依赖：无。
- [x] 1.2 [media] 转写接入
  - 文件：`src/vidlens/media/transcribe.py`、`tests/media/test_transcribe.py`。
  - 验收：语音识别 `zh` 分段转简体；`zh-Hant` 字幕转简体且语言不变；`en` 不变。
  - 依赖：1.1。

## 2. 验收

- [x] 2.1 [infra] 本机门禁：ruff、format、mypy、pytest、`openspec validate --strict`。依赖：1.2。
- [x] 2.2 [e2e] 临时实例上传 12.5 分钟中文音频：报告附录为简体，记录转写耗时。依赖：2.1。
- [ ] 2.3 [infra] 独立审查与 CI（含 ubuntu / macOS 安装 `opencc` 预编译包）；写 `verification.md`。依赖：2.2。
