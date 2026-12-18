# 验证报告（阶段 ⑥）

**Change**：`add-douyin`  **模式**：标准  **分支**：`feat/douyin`（PR #12）  **Verifier**：Orchestrator 本机门禁 + 浏览器验收 + 真实网络巡检；GitHub Actions（CI、巡检）；独立 Reviewer（sonnet，非 Implementer）  **日期**：2026-12-18

## 门禁结果

| 门禁 | 结果 | 证据 |
| --- | --- | --- |
| lint + 格式 | 通过 | `uv run ruff check .`：All checks passed；`ruff format --check`：123 files already formatted |
| 类型（mypy strict） | 通过 | no issues found in 35 source files |
| 单元 / 集成测试 | 通过 | `uv run pytest -q`：419 passed, 5 deselected |
| 前端语法 | 通过 | `node --check src/vidlens/web/static/app.js` |
| 本机真实网络巡检（抖音） | 通过 | `uv run pytest -m network tests/canary -k douyin`：1 passed（解析 + 下载 + 抽帧） |
| CI | 通过 | PR #12 `341369e`：`ci` 两次（push / pull_request）均 `check (ubuntu-latest)`、`check (macos-latest)` success |
| GitHub 托管机器巡检（design D7） | 通过，无需降级 | `canary` run 50332649001：ubuntu、macOS 均 `test_douyin_download_and_frames PASSED`，`3 passed, 2 skipped`（YouTube 两项因数据中心 IP 人机验证跳过，符合既有设计）；抖音分享页可从海外托管机器访问，D7 的「CI 跳过」降级方案未启用 |

## 浏览器验收（真实服务，独立数据目录 `/tmp/vidlens-dy`，whisper tiny）

证据在 `evidence/`：

| 场景 | 结果 | 证据 |
| --- | --- | --- |
| 粘贴 `https://live.douyin.com/123456` | 被拒：「只支持单个视频的链接，该子域名暂不支持。」，不建任务 | `01-live-link-rejected.png` |
| 粘贴 App 风格分享文案（含 `douyin.com/jingxuan?modal_id=6961737553342991651`） | 解析 → 下载 → 语音识别 → 抽帧 → AI 分析；本机无模型凭据，按预期停在 LLM_NOT_CONFIGURED | `02-douyin-share-text-reached-analysis.png`；meta：标题「#杨超越  小小水手带你去远航❤️」、作者「杨超越」、19.782 秒、2021-05-13、原链接 `https://www.douyin.com/video/6961737553342991651`；视频 720×1280 h264 + aac，19.7 秒；10 张关键帧 |
| 真实短链 `https://v.douyin.com/iRNBho6u/`（指向不可见作品） | 短链展开成功；VIDEO_UNAVAILABLE「该抖音作品无法观看：抱歉，作品不见了（因作品权限或已被删除，无法观看，去看看其他作品吧）」 | `03-short-link-unavailable.png` |
| 文档头部与时间戳 | 平台「抖音」、原链接为规范地址；要点与截图时间戳为纯文本（真实渲染器 + 真实任务文件，仅分析结果为替身） | `04-report-header.md` |

## 实现偏差

- 实现者报告的「loaderData 键名」偏差实为对 design D4 的正确理解（键为字面量 `video_(id)/page`），无行为偏差。
- `_map_ydl_error` 除 `exc_info[1]`、`__cause__` 外还检查 `__context__`，兼容 yt-dlp 不同包装方式；属增强，不改变其他平台的映射。

## 审查

独立 Reviewer 两轴审查结论「修复后通过」，无安全问题；逐条确认了仿冒域名、userinfo 注入、短链跳转目标、视频地址白名单、识别阶段不联网、textContent 防注入、`allowed_extractors=[]` 不加载内置提取器、YouTube / X 错误映射无回归。3 条建议全部采纳（`341369e`）：

1. 短链跳转响应未关闭 → 取出最终地址后立即关闭（成功与被拒两条路径均有测试）。
2. download 路径注册 `DouyinShareIE` 无单测 → 补测试。
3. `note_(id)/page` 键降级无单测 → 补视频与图文两个测试。

复审（同一 Reviewer，核对 `341369e`）：3 条均「已解决」，无新问题，结论「通过」。

## 已知限制

1. 分享页为非官方接口，抖音改版会导致失效；由每周巡检发现（CI 与本机）。
2. 本机无模型凭据，抖音任务未在真实环境跑完 AI 分析与报告生成；这两步与其他平台共用。
3. 只支持公开视频作品；图文、直播、合集、需登录作品不支持（proposal 明确不做）。

## 结论

- [x] 本机门禁、浏览器验收、CI、托管机器巡检、独立审查与复审均通过，可进入 ⑦
