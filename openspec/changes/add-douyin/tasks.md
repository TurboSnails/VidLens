# 任务：add-douyin

## 1. 契约

- [x] 1.1 [infra] `models.py`：`SUPPORTED_PLATFORMS` 加入 `Platform.DOUYIN`；`tests/test_contracts.py` 同步断言。文件：models.py、tests/test_contracts.py。验收：契约测试通过。依赖：无。Owner：Orchestrator。

## 2. 后端（同一 Implementer 串行）

- [x] 2.1 [backend] 最窄端到端路径：`sources/douyin_ie.py` 的 `parse_share_page` 与 `DouyinShareIE`（D4），`sources/douyin.py` 处理器（D3），`base.py` 的 `extra_extractors`，`ytdlp.py` 注册额外提取器与 `_map_ydl_error` 解包，`wiring.py` 路由。文件：sources/douyin_ie.py、sources/douyin.py、sources/base.py、sources/youtube.py、sources/x.py、sources/ytdlp.py、wiring.py 及对应测试。验收：离线单测覆盖 video-acquisition 规范 6 个场景；`uv run python -c` 用真实样例 `https://www.douyin.com/video/6961737553342991651` 经 `YtDlpSource.resolve` 得到标题与 19.8 秒时长。依赖：1.1。
- [x] 2.2 [backend] 链接识别：`url.py` 移除抖音「未支持」、子域兜底、提示文案（D3）。文件：sources/url.py、tests/sources/。验收：link-resolution 规范 7 个场景均有测试。依赖：2.1。
- [x] 2.3 [backend] 文案：`app.js` 的 UNSUPPORTED_URL 文案、`index.html` 标语与输入框占位、README 支持平台说明加入抖音。验收：`node --check` 通过；README 渲染正确。依赖：2.2。
- [x] 2.4 [backend] 巡检：`tests/canary/test_canary.py` 增加抖音样例（解析 + 下载 + 抽帧），只用写死的公开视频。验收：本机 `uv run pytest -m network tests/canary -k douyin` 通过。依赖：2.1。

## 3. 验证

- [x] 3.1 [infra] 门禁：ruff、format、mypy strict、pytest、`node --check`。依赖：2.x。
- [x] 3.2 [web] 浏览器验收：粘贴抖音样例链接跑到 AI 分析阶段（有凭据时跑完）；粘贴 `live.douyin.com` 链接被拒；截图存 `evidence/`。依赖：3.1。
- [x] 3.3 [infra] PR 巡检在 GitHub 托管机器上的抖音结果；如稳定失败按 design D7 处理。依赖：3.1。
- [x] 3.4 [infra] 独立 Reviewer（≠ Implementer）按 Spec 与 Standards 两轴审查，修复后复审；写 `verification.md`。依赖：3.2。
