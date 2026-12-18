"""FastAPI 应用工厂。占位实现，由任务 7.4（泳道 D）替换。"""

from fastapi import FastAPI

from vidlens.config import Settings


def create_app(settings: Settings) -> FastAPI:
    raise NotImplementedError("任务 7.4 实现")
