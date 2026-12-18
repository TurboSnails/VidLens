"""依赖装配（占位实现，任务 9.1 由 Orchestrator 替换）。"""

from vidlens.config import Settings
from vidlens.jobs.manager import JobManager
from vidlens.stages import ReportExporter


def build_manager(settings: Settings) -> JobManager:
    """构建并返回 JobManager（包含所有真实依赖）。任务 9.1 实现。"""
    raise NotImplementedError("任务 9.1 实现")


def build_exporter() -> ReportExporter:
    """构建并返回 ReportExporter。任务 9.1 实现。"""
    raise NotImplementedError("任务 9.1 实现")
