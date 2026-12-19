# 任务：add-bilibili

## 1. 契约

- [x] 1.1 [infra] 契约改动。
  - 内容：`models.py` 的 `SUPPORTED_PLATFORMS` 加入 `Platform.BILIBILI`；`tests/test_contracts.py` 同步断言（B 站不再是「已知未支持」）。
  - 文件：`models.py`、`tests/test_contracts.py`。
  - 验收：契约测试通过。
  - 依赖：无。Owner：Orchestrator。

## 2. 后端（同一 Implementer 串行）

- [x] 2.1 [backend] 最窄端到端路径。
  - 内容：
    - `sources/bilibili.py` 的 `canonical_video_url` 和处理器（D3）
    - `sources/bilibili_ie.py` 的 `BilibiliShortIE`（D4）
    - `ytdlp.py` 的 B 站选项与 `webpage_url`（D5）
    - `wiring.py` 路由
  - 文件：`sources/bilibili.py`、`sources/bilibili_ie.py`、`sources/ytdlp.py`、`wiring.py` 及对应测试。
  - 验收：
    - 离线单测覆盖 D7 的前三项。
    - 用 `uv run python -c` 对真实样例 `https://www.bilibili.com/video/BV1bK411W797?p=2` 调 `YtDlpSource.resolve`，得到含「p02」的标题和约 97.9 秒的时长。
  - 依赖：1.1。
- [x] 2.2 [backend] 链接识别。
  - 内容：`url.py` 移除 B 站的「未支持」，导入处理器，提示文案改为与平台无关的写法（D3）。
  - 文件：`sources/url.py`、`tests/sources/test_url.py`。
  - 验收：link-resolution 增量规范中的 B 站相关场景都有测试；原 B 站「未支持」测试改为新断言。
  - 依赖：2.1。
- [x] 2.3 [backend] 错误说明。
  - 内容：`_ERROR_MAP` 新增 D6 的三条。
  - 文件：`sources/ytdlp.py`、`tests/sources/test_ytdlp.py`。
  - 验收：video-acquisition 增量规范中的「已删除或地区受限」「B 站限流」「需要登录」三个场景都有测试。
  - 依赖：2.1。
- [x] 2.4 [backend] 文案。
  - 内容：`app.js` 的 UNSUPPORTED_URL 文案和平台名，`index.html` 的标语和占位，README 的支持平台说明，都加入 B 站。
  - 验收：`node --check` 通过。
  - 依赖：2.2。
- [x] 2.5 [backend] 巡检。
  - 内容：`tests/canary/test_canary.py` 增加 B 站多 P 样例 `BV1bK411W797?p=2`，覆盖解析、下载和抽帧。
  - 验收：本机运行 `uv run pytest -m network tests/canary -k bilibili` 通过。
  - 依赖：2.1。

## 3. 验证

- [x] 3.1 [infra] 门禁。
  - 内容：ruff、format、mypy strict、pytest、`node --check`。
  - 依赖：2.x。
- [x] 3.2 [web] 浏览器验收。
  - 内容：
    - 粘贴 B 站分享文案（`b23.tv` 短链）跑到 AI 分析阶段；有凭据时跑完。
    - 粘贴番剧链接，确认被拒。
    - 截图存 `evidence/`。
  - 依赖：3.1。
- [x] 3.3 [infra] PR 巡检。
  - 内容：看 GitHub 托管机器上的 B 站结果；如果稳定失败，按 design D8 处理。
  - 依赖：3.1。
- [x] 3.4 [infra] 独立审查。
  - 内容：独立 Reviewer（不能是 Implementer）按 Spec 和 Standards 两个方面审查，修复后复审；写 `verification.md`。
  - 依赖：3.2。
