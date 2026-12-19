# 验证记录：clarify-llm-errors（2026-12-19）

| 检查 | 命令 / 做法 | 结果 |
| --- | --- | --- |
| 先写测试（红） | 新增 `TestAPIErrorMessages`，MockTransport 返回真实格式错误体，SDK 按状态码 + error_code 映射错误类型 | 11 个新测试先全部失败 |
| 实现后（绿） | `uv run pytest tests/analysis/test_analyzer.py` | 通过（含原有用例） |
| lint / 格式 | `uv run ruff check . && uv run ruff format --check .` | 通过 |
| 类型 | `uv run mypy src` | 35 个文件无问题 |
| 全量测试 | `uv run pytest` | 431 passed |
| 真实复现 | 用被停用的真实组织，对抖音任务现成文件调用分析器 | `LLM_ERROR`，说明含「组织已被 Anthropic 停用」、申诉链接、换凭据办法、API 原文（含 Reference）与请求 ID；服务日志记录状态码、类型、error_code、请求 ID、原因 |
| 网页显示 | 本分支临时实例（8766，数据副本）对抖音任务点「重试」后打开详情 | 说明完整换行显示，见 `evidence/error-message.png`（仓库公开，截图中的申诉参考号与请求 ID 已遮挡） |

覆盖的错误：组织停用（有/无申诉链接）、401、403、402、消费上限 429、普通 429、529、其他 400、超长原因截断、日志记录。错误码不变（401/403 仍为 `LLM_NOT_CONFIGURED`，其余 `LLM_ERROR`）。

独立审查（Reviewer 子 Agent，非实现者）：无阻断、无必须修改项。已核对 SDK 类层级（消费上限类继承 RateLimitError、OrganizationOnHoldError 继承 BadRequestError、OverloadedError 继承 InternalServerError），判断顺序正确；body / api_message / details / request_id 缺失时均安全；无密钥泄露路径。小建议未采纳：403 `linked_billing_required` 归入「无权限」说明——情况罕见，说明中已附 API 原文，且改为结算类会与「403 → LLM_NOT_CONFIGURED」规范冲突。
