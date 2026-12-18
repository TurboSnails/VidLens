"""FastAPI 应用工厂：路由、错误处理、静态页面。"""

import os
import shutil
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.jobs.manager import JobManager
from vidlens.models import JobStatus
from vidlens.stages import ReportExporter

_STATIC_DIR = Path(__file__).parent.parent / "web" / "static"

# 错误码 → HTTP 状态码
_CODE_STATUS: dict[str, int] = {
    ErrorCode.INVALID_INPUT: 400,
    ErrorCode.UNSUPPORTED_URL: 400,
    ErrorCode.PLATFORM_NOT_SUPPORTED_YET: 400,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.INVALID_STATE: 409,
}


def _error_response(code: str, message: str) -> JSONResponse:
    status = _CODE_STATUS.get(code, 500)
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _health_check(settings: Settings, home_dir: Path | None = None) -> dict[str, Any]:
    ffmpeg_ok = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None

    # LLM 凭据检测：环境变量或配置目录
    llm_configured = False
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        llm_configured = True
    else:
        base = home_dir if home_dir is not None else Path.home()
        config_dir = base / ".config" / "anthropic"
        if config_dir.exists() and any(config_dir.iterdir()):
            llm_configured = True

    return {
        "ffmpeg": ffmpeg_ok,
        "llm_configured": llm_configured,
        "model": settings.model,
        "whisper_model": settings.whisper_model,
    }


def create_app(
    settings: Settings,
    manager: JobManager | None = None,
    exporter: ReportExporter | None = None,
    _home_dir: Path | None = None,  # 测试注入
) -> FastAPI:
    """创建 FastAPI 应用。"""

    _manager: JobManager
    _exporter: ReportExporter

    if manager is None:
        from vidlens.wiring import build_manager

        _manager = build_manager(settings)
    else:
        _manager = manager

    if exporter is None:
        from vidlens.wiring import build_exporter

        _exporter = build_exporter()
    else:
        _exporter = exporter

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        _manager.start()
        try:
            yield
        finally:
            _manager.stop()

    app = FastAPI(title="VidLens", lifespan=lifespan)

    # ── 健康检查 ──────────────────────────────────────────────────────
    @app.get("/api/health")
    async def health() -> JSONResponse:
        return JSONResponse(_health_check(settings, _home_dir))

    # ── 任务 ───────────────────────────────────────────────────────────
    class SubmitBody(BaseModel):
        input: str

    @app.post("/api/jobs", status_code=201)
    async def create_job(body: SubmitBody) -> JSONResponse:
        try:
            job = _manager.submit(body.input)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse(job.model_dump(mode="json"), status_code=201)

    @app.get("/api/jobs")
    async def list_jobs() -> JSONResponse:
        jobs = _manager.list()
        return JSONResponse({"jobs": [j.model_dump(mode="json") for j in jobs]})

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str) -> JSONResponse:
        try:
            job = _manager.get(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse(job.model_dump(mode="json"))

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str) -> JSONResponse:
        try:
            job = _manager.cancel(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse(job.model_dump(mode="json"))

    @app.post("/api/jobs/{job_id}/retry")
    async def retry_job(job_id: str) -> JSONResponse:
        try:
            job = _manager.retry(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse(job.model_dump(mode="json"))

    @app.get("/api/jobs/{job_id}/report")
    async def get_report(job_id: str) -> JSONResponse:
        try:
            job = _manager.get(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)

        if job.status != JobStatus.DONE:
            return _error_response(ErrorCode.INVALID_STATE, "任务尚未完成，无法获取文档")

        report_path = settings.jobs_dir / job_id / "report" / "report.md"
        if not report_path.exists():
            return _error_response(ErrorCode.NOT_FOUND, "文档文件不存在")

        md = report_path.read_text(encoding="utf-8")
        html = _exporter.preview_html(md, job_id)
        return JSONResponse({"markdown": md, "html": html})

    @app.get("/api/jobs/{job_id}/report.zip")
    async def get_report_zip(job_id: str) -> Response:
        try:
            job = _manager.get(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)

        if job.status != JobStatus.DONE:
            return _error_response(ErrorCode.INVALID_STATE, "任务尚未完成，无法下载文档")

        job_dir = settings.jobs_dir / job_id
        zip_data = _exporter.zip_bytes(job_dir)
        return Response(
            content=zip_data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="vidlens-{job_id}.zip"'},
        )

    @app.get("/api/jobs/{job_id}/files/{file_path:path}")
    async def get_file(job_id: str, file_path: str) -> Response:
        try:
            _manager.get(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)

        job_dir = (settings.jobs_dir / job_id).resolve()
        try:
            target = (job_dir / file_path).resolve()
        except Exception as exc:
            raise HTTPException(status_code=404) from exc

        # 目录穿越校验
        try:
            target.relative_to(job_dir)
        except ValueError as exc:
            raise HTTPException(status_code=404) from exc

        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404)

        return FileResponse(str(target))

    # ── 静态页面 ───────────────────────────────────────────────────────
    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(str(_STATIC_DIR / "index.html"))

    if _STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    # ── 请求体校验错误 → 400 ──────────────────────────────────────────
    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": ErrorCode.INVALID_INPUT, "message": "请求参数无效"}},
            status_code=400,
        )

    return app
