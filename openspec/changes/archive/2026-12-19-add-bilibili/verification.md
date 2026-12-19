# 验证报告（阶段 ⑥）

**Change**：`add-bilibili`  **模式**：标准  **分支**：`feat/add-bilibili`（PR #18，合并为 `abd1063`）  **Verifier**：Orchestrator 本机门禁 + 浏览器验收 + 真实网络巡检；独立 Reviewer（sonnet，非 Implementer）；GitHub Actions（CI、巡检）  **日期**：2026-12-19

## 门禁结果

| 门禁 | 结果 | 证据 |
| --- | --- | --- |
| lint + 格式 | 通过 | `uv run ruff check .`：All checks passed；`ruff format --check` 无改动 |
| 类型（mypy strict） | 通过 | no issues found in 37 source files |
| 单元 / 集成测试 | 通过 | `uv run pytest -q`：521 passed, 6 deselected（含巡检降级的 3 个离线测试） |
| 前端语法 | 通过 | `node --check src/vidlens/web/static/app.js` |
| OpenSpec | 通过 | `openspec validate add-bilibili --strict`：valid |
| 本机真实网络巡检（B 站） | 通过 | `uv run pytest -m network tests/canary -k bilibili`：1 passed（第 2 P 解析 + 下载 + 抽帧，18.8 秒） |
| CI | 通过 | PR #18 `b5e07a9`：`ci` 两次（push / pull_request）均 `check (ubuntu-latest)`、`check (macos-latest)` success |
| GitHub 托管机器巡检（design D8） | 通过，启用降级 | 首次 run 50494679124：ubuntu、macOS 的 B 站用例均因 `HTTP Error 412` 失败（数据中心 IP 被限流；抖音、X 通过）。按 D8 加入「限流重试 3 次后 CI 跳过、本机严格失败」后，run 50495180113：ubuntu、macOS 均 `3 passed, 3 skipped`，B 站跳过原因「B 站连续 3 次限流…（B 站对数据中心 IP 常见 412，结果不确定）」，YouTube 两项照旧因人机验证跳过。本机严格模式 `VIDLENS_CANARY_STRICT_BILIBILI=1` 下 B 站用例通过 |

## 真实链路核对（`YtDlpSource`，本机网络）

| 输入 | 结果 |
| --- | --- |
| 分享文案 `【物语-哔哩哔哩】 https://b23.tv/BV1bK411W797` | 短链展开 → 原链接 `https://www.bilibili.com/video/BV1bK411W797`；标题「物语中的人物是如何吐槽自己的OP的 p01 Staple Stable/战场原+羽川」，90.3 秒，UP 主「打牌还是打桩」，2020-05-16 |
| `https://www.bilibili.com/video/BV1bK411W797?p=2` | 标题含「p02 帰り道/894+羽川」，97.9 秒；下载为 1280×720 **h264** + aac（D5 生效，未改前同类视频选中的是 AV1） |
| `https://b23.tv/ep123`（跳到番剧） | `UNSUPPORTED_URL`「该短链接没有指向 B 站的单个视频（番剧、直播、空间等暂不支持），只支持单个视频的链接。」 |
| `https://b23.tv/zzzzzzz`（不跳转） | `VIDEO_UNAVAILABLE`「该 B 站短链接无效或已过期。」 |
| `https://www.bilibili.com/video/BV1GJ411x7h7`（B 站提示可能删除或地区受限） | `VIDEO_UNAVAILABLE`「该视频可能已被删除，或在当前地区不可观看。」 |

## 浏览器验收（真实服务，独立端口 8766 与临时数据目录，验收后已停止并删除）

证据在 `evidence/`：

| 场景 | 结果 | 证据 |
| --- | --- | --- |
| 粘贴 `https://www.bilibili.com/bangumi/play/ep123` | 被拒：「只支持单个视频的链接，不支持频道页、主页、播放列表、直播或番剧等页面。」，不建任务 | `01-bangumi-link-rejected.png` |
| 粘贴 B 站分享文案（`b23.tv` 短链） | 解析 → 下载 → 语音识别（20 段，识别为日语）→ 抽帧（20 张）→ AI 分析，共约 35 秒；当前 Claude 组织被停用，按预期停在 `LLM_ERROR` 并显示清楚的说明。截图中的申诉参考号与请求 ID 已遮盖 | `02-b23-share-text-reached-analysis.png` |

## 审查

独立 Reviewer 两轴审查：Spec 轴所有场景均已实现并有测试；Standards 轴无 blocker、无安全问题（识别阶段不联网、`allowed_extractors=["bilibili"]`、短链只取跳转地址不读内容、仿冒域名均被拒）。4 条意见全部采纳：

1. README「尚未实现」仍写着 B 站 → 删除。
2. 短链提取器 `url_result` 未带 `video_id`（与 design D4 不一致）→ 补上并加断言。
3. userinfo 仿冒（`https://www.bilibili.com@evil.example/…`）无测试 → 在链接识别与规范化两处补测试。`url.py` 的 `_hostname` 为既有实现，结果安全，本次不改。
4. 端口形式无测试 → 补测试；design D3 标题澄清短链只由 `normalize` 处理。

复审（同一 Reviewer）：全部「已解决」，无新问题，结论「通过」。

巡检降级（`b5e07a9`）另经同一 Reviewer 审查：重试与跳过逻辑正确，限流以外的错误照常失败，与既有 autouse fixture 无冲突，规范增量保留了原有全部场景；结论「通过」。一条 nit 未采纳：「本机巡检通过」场景描述只写了 YouTube、X，这是既有文字，B 站已由「B 站多 P 样例」场景覆盖。

## 已知限制

1. GitHub 托管机器访问 B 站会被限流，CI 巡检中 B 站用例通常记为跳过；B 站链路的真实验证依赖本机每周巡检（严格模式）。
2. 依赖 yt-dlp 内置 B 站提取器，B 站改版会导致失效；由每日 yt-dlp 升级 PR 与每周巡检发现。
3. 不读取 cookies，拿不到 B 站字幕，一律走语音识别；会员、充电专属视频不支持。
4. 当前 Claude 组织被停用，B 站任务未在真实环境跑完 AI 分析与报告生成；这两步与其他平台共用。

## 结论

- [x] 本机门禁、真实链路、浏览器验收、CI、托管机器巡检（降级后）、独立审查与复审均通过，可进入 ⑦
