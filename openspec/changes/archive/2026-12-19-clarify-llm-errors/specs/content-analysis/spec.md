## MODIFIED Requirements

### Requirement: 分析失败处理
系统 SHALL 区分以下失败：未配置模型凭据 `LLM_NOT_CONFIGURED`（说明中给出配置方法）、模型拒答 `ANALYSIS_REFUSED`、输出被截断或不符合结构 `ANALYSIS_INCOMPLETE`、调用失败 `LLM_ERROR`。Claude API 返回错误时，说明 SHALL 用中文写明原因与用户可采取的处理办法，并附请求 ID；凭据无效、过期或无权限时错误码 SHALL 为 `LLM_NOT_CONFIGURED`。服务日志 SHALL 记录 API 返回的状态码、错误类型、错误代码、请求 ID 与原因。

#### Scenario: 未配置凭据
- **WHEN** 本机没有任何 Claude API 凭据
- **THEN** 任务在分析阶段失败，错误码 `LLM_NOT_CONFIGURED`，说明中提到 `ant auth login` 或 `ANTHROPIC_API_KEY`

#### Scenario: 凭据无效或已过期
- **WHEN** API 返回 401
- **THEN** 错误码 `LLM_NOT_CONFIGURED`，说明提示凭据无效或已过期，并给出 `ant auth login` 与 `ANTHROPIC_API_KEY` 两种处理办法

#### Scenario: 组织被停用
- **WHEN** API 返回组织被停用（`organization_on_hold`），并附申诉链接
- **THEN** 错误码 `LLM_ERROR`，说明写明组织已被停用，包含该申诉链接，并提示可改用其他组织的凭据后重试

#### Scenario: 余额不足或达到消费上限
- **WHEN** API 返回 402，或返回消费上限类 429
- **THEN** 错误码 `LLM_ERROR`，说明提示到 Claude Console 的结算页处理后重试

#### Scenario: 限流或服务繁忙
- **WHEN** API 返回其他 429，或 5xx
- **THEN** 错误码 `LLM_ERROR`，说明提示稍后重试，并附请求 ID

#### Scenario: 其他 API 错误
- **WHEN** API 返回上述以外的错误
- **THEN** 错误码 `LLM_ERROR`，说明包含状态码、API 返回的原因与请求 ID

#### Scenario: 模型拒答
- **WHEN** 模型返回拒答
- **THEN** 任务失败，错误码 `ANALYSIS_REFUSED`
