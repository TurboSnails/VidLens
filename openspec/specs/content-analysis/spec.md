# content-analysis Specification

## Purpose

结合转写文本与截图理解视频内容，判断它是「项目型」还是「内容型」，按类型输出结构化分析，并给出「可作为新项目参考」或「仅作内容汇总」的建议与理由。

## Requirements

### Requirement: 多模态输入
系统 SHALL 把视频元数据、带时间戳的转写文本和全部最终截图（各自标注编号与时间戳）在一次请求中提交给多模态大模型。

#### Scenario: 构造分析请求
- **WHEN** 任务有 12 张截图和一份转写
- **THEN** 分析请求中包含 12 张图片，每张前有「编号 @ 时间」标注，并包含完整转写文本

### Requirement: 类型判定与置信度
系统 SHALL 输出视频类型（`project` 项目型 / `content` 内容型）、0 到 1 之间的置信度和判定理由。

#### Scenario: 产品演示视频
- **WHEN** 视频是一个 App 的功能演示
- **THEN** 分析结果类型为 `project`，置信度在 [0, 1] 内

### Requirement: 按类型输出结构
系统 SHALL 按类型输出：项目型包括产品摘要、功能清单（每项可引用截图）、页面/模块拆解（每项引用截图）、交互流程、技术栈推测（附依据）、复刻难度（低/中/高）及理由、是否值得做与差异化方向；内容型包括一句话总结、核心观点、要点列表（每项可引用截图与时间戳）、金句、适合人群、是否值得深入与相关延伸。

#### Scenario: 内容型结果
- **WHEN** 视频是知识分享
- **THEN** 结果含一句话总结、核心观点、要点列表、金句、适合人群和延伸方向

### Requirement: 建议结论
系统 SHALL 输出建议 `new_project_reference`（可作为新项目参考）或 `content_summary`（仅作内容汇总），附理由。

#### Scenario: 给出建议
- **WHEN** 分析完成
- **THEN** 结果中包含建议值与理由

### Requirement: 结果校验
系统 SHALL 校验模型输出符合约定结构；分析中引用的截图编号若不存在于本次截图中，系统 MUST 移除该引用而不是让文档出现坏图；置信度超出 [0,1] 时截断到边界。

#### Scenario: 引用不存在的截图
- **WHEN** 模型在某个要点中引用了 `F99`，而本次只有 `F01`–`F12`
- **THEN** 该引用被移除，要点本身保留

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

### Requirement: 纯音频分析
对纯音频任务，系统 SHALL 在分析请求中说明「这是一段纯音频，没有画面，请只依据转写文本分析」，不附任何图片，并要求所有 `frame_ids` 留空；若转写没有任何语音片段，系统 SHALL 在调用模型之前以 `TRANSCRIBE_FAILED` 失败，说明为「音频里没有识别到语音，无法分析」，不发起模型请求。

#### Scenario: 构造音频分析请求
- **WHEN** 纯音频任务有一份 120 段的转写
- **THEN** 分析请求中没有图片，包含纯音频说明与完整转写文本，输出要求说明不得引用截图编号

#### Scenario: 音频里没有语音
- **WHEN** 纯音频任务的转写结果没有任何语音片段（如纯音乐或静音）
- **THEN** 任务失败，错误码 `TRANSCRIBE_FAILED`，说明为「音频里没有识别到语音，无法分析」，不调用模型
