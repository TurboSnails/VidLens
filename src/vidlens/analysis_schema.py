"""AI 分析的结构化输出模型（发给 Claude 的 output_format，也是文档渲染的输入）。

契约文件：只由 Orchestrator 修改，其他模块只读。
数值范围不写进 schema（结构化输出不保证支持），由 analysis/analyzer.py 后处理。
"""

from enum import StrEnum

from pydantic import BaseModel, Field


class VideoType(StrEnum):
    PROJECT = "project"  # 项目型：产品 / App 演示、技术实现
    CONTENT = "content"  # 内容型：知识、观点、教程


class Recommendation(StrEnum):
    NEW_PROJECT_REFERENCE = "new_project_reference"  # 可作为新项目参考
    CONTENT_SUMMARY = "content_summary"  # 仅作内容汇总


class Difficulty(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Feature(BaseModel):
    name: str
    description: str
    frame_ids: list[str] = Field(description="相关截图编号，如 F03；没有则为空列表")


class PageBreakdown(BaseModel):
    name: str = Field(description="页面或模块名称")
    description: str = Field(description="页面结构、主要元素与作用")
    frame_ids: list[str] = Field(description="展示该页面的截图编号")


class TechGuess(BaseModel):
    item: str = Field(description="推测的技术、框架或服务")
    evidence: str = Field(description="推测依据")


class ProjectAnalysis(BaseModel):
    product_summary: str = Field(description="这是一个什么产品，解决什么问题")
    features: list[Feature]
    pages: list[PageBreakdown]
    interaction_flow: list[str] = Field(description="按顺序描述的关键交互步骤")
    tech_stack: list[TechGuess]
    difficulty: Difficulty = Field(description="复刻难度")
    difficulty_reason: str
    worth_building: str = Field(description="是否值得做及原因")
    differentiation: list[str] = Field(description="可以差异化的方向")


class KeyPoint(BaseModel):
    title: str
    detail: str
    timestamp_s: float | None = Field(description="该要点在视频中出现的秒数，未知则为 null")
    frame_ids: list[str] = Field(description="相关截图编号；没有则为空列表")


class Quote(BaseModel):
    text: str
    timestamp_s: float | None


class ContentAnalysis(BaseModel):
    one_liner: str = Field(description="一句话总结")
    core_views: list[str] = Field(description="核心观点")
    key_points: list[KeyPoint]
    quotes: list[Quote] = Field(description="金句摘录，原话")
    audience: list[str] = Field(description="适合谁看")
    worth_deeper: str = Field(description="是否值得深入及原因")
    extensions: list[str] = Field(description="相关延伸：可以继续了解的主题或资源")


class VideoAnalysis(BaseModel):
    video_type: VideoType
    confidence: float = Field(description="类型判定置信度，0 到 1")
    type_reason: str = Field(description="类型判定理由")
    recommendation: Recommendation
    recommendation_reason: str
    summary: str = Field(description="项目型：产品摘要；内容型：一句话总结")
    project: ProjectAnalysis | None = Field(description="项目型时填写，否则为 null")
    content: ContentAnalysis | None = Field(description="内容型时填写，否则为 null")
