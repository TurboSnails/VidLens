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
系统 SHALL 区分以下失败：未配置模型凭据 `LLM_NOT_CONFIGURED`（说明中给出配置方法）、模型拒答 `ANALYSIS_REFUSED`、输出被截断或不符合结构 `ANALYSIS_INCOMPLETE`、调用失败 `LLM_ERROR`（附状态码与请求 ID）。

#### Scenario: 未配置凭据
- **WHEN** 本机没有任何 Claude API 凭据
- **THEN** 任务在分析阶段失败，错误码 `LLM_NOT_CONFIGURED`，说明中提到 `ant auth login` 或 `ANTHROPIC_API_KEY`

#### Scenario: 模型拒答
- **WHEN** 模型返回拒答
- **THEN** 任务失败，错误码 `ANALYSIS_REFUSED`
