"""FastAPI 应用工厂：路由、错误处理、静态页面。"""

import os
import shutil
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.jobs.manager import JobManager
from vidlens.models import LLM_PROVIDER_NAMES, JobStatus, LlmProvider
from vidlens.sources.local import UPLOAD_EXTENSIONS, probe_media, sanitize_display_name
from vidlens.stages import ReportExporter

_STATIC_DIR = Path(__file__).parent.parent / "web" / "static"

_MB = 1024 * 1024
_WRITE_BATCH = 4 * _MB

# 错误码 → HTTP 状态码
_CODE_STATUS: dict[str, int] = {
    ErrorCode.INVALID_INPUT: 400,
    ErrorCode.UNSUPPORTED_URL: 400,
    ErrorCode.PLATFORM_NOT_SUPPORTED_YET: 400,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.INVALID_STATE: 409,
    ErrorCode.UNSUPPORTED_FILE: 400,
    ErrorCode.FILE_TOO_LARGE: 413,
    ErrorCode.INSUFFICIENT_STORAGE: 507,
    ErrorCode.VIDEO_TOO_LONG: 400,
}

# HTTP 状态码 → (错误码, 中文说明)，用于全局 HTTPException 处理器
_STATUS_ERROR: dict[int, tuple[ErrorCode, str]] = {
    400: (ErrorCode.INVALID_INPUT, "请求格式不正确"),
    404: (ErrorCode.NOT_FOUND, "接口不存在"),
    405: (ErrorCode.INVALID_INPUT, "不支持该请求方法"),
    422: (ErrorCode.INVALID_INPUT, "请求参数不正确"),
}


def _error_response(code: str, message: str) -> JSONResponse:
    status = _CODE_STATUS.get(code, 500)
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _claude_configured(home_dir: Path) -> bool:
    """Claude 凭据：环境变量，或 `ant auth login` 写入的配置目录。"""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    config_dir = home_dir / ".config" / "anthropic"
    return config_dir.exists() and any(config_dir.iterdir())


def _gemini_configured() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))


def _codex_configured(settings: Settings, home_dir: Path) -> bool:
    """Codex：能找到命令，且已登录（auth.json）或设置了 CODEX_API_KEY。只读本机状态。"""
    found = (
        Path(settings.codex_bin).is_file()
        if settings.codex_bin
        else shutil.which("codex") is not None
    )
    if not found:
        return False
    if os.environ.get("CODEX_API_KEY"):
        return True
    codex_home = os.environ.get("CODEX_HOME")
    base = Path(codex_home) if codex_home else home_dir / ".codex"
    return (base / "auth.json").is_file()


def _health_check(settings: Settings, home_dir: Path | None = None) -> dict[str, Any]:
    ffmpeg_ok = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
    home = home_dir if home_dir is not None else Path.home()

    configured = {
        LlmProvider.CODEX: _codex_configured(settings, home),
        LlmProvider.GEMINI: _gemini_configured(),
        LlmProvider.CLAUDE: _claude_configured(home),
    }
    models: dict[LlmProvider, str | None] = {
        LlmProvider.CODEX: settings.codex_model,
        LlmProvider.GEMINI: settings.gemini_model,
        LlmProvider.CLAUDE: settings.model,
    }

    return {
        "ffmpeg": ffmpeg_ok,
        # 默认分析模型是否可用（只用 Claude 时与原含义相同）
        "llm_configured": configured[settings.llm_provider],
        "llm_provider": settings.llm_provider.value,
        "llm_providers": [
            {
                "id": p.value,
                "name": LLM_PROVIDER_NAMES[p],
                "configured": configured[p],
                "model": models[p],
            }
            for p in LlmProvider
        ],
        "model": settings.model,
        "whisper_model": settings.whisper_model,
        "max_upload_mb": settings.max_upload_mb,
        "upload_extensions": sorted(UPLOAD_EXTENSIONS),
        "max_audio_duration_s": settings.max_audio_duration_s,
    }


def _parse_provider(value: str | None) -> LlmProvider | None:
    """校验请求中的分析模型；未指定返回 None，非法抛 INVALID_INPUT。"""
    if value is None or value == "":
        return None
    try:
        return LlmProvider(value)
    except ValueError:
        choices = "、".join(p.value for p in LlmProvider)
        raise VidLensError(ErrorCode.INVALID_INPUT, f"分析模型只能是 {choices} 之一") from None


def create_app(
    settings: Settings,
    manager: JobManager | None = None,
    exporter: ReportExporter | None = None,
    _home_dir: Path | None = None,  # 测试注入
    _extra_allowed_hosts: list[str] | None = None,  # 测试注入（issue 12）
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
    app.state.manager = _manager

    # ── issue 12: 信任主机中间件（DNS rebinding 防护）────────────────────
    _allowed_hosts = ["127.0.0.1", "localhost"]
    if _extra_allowed_hosts:
        _allowed_hosts = _allowed_hosts + _extra_allowed_hosts
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=_allowed_hosts)

    # ── issue 12: Origin 检查（非 GET/HEAD 请求）────────────────────────
    @app.middleware("http")
    async def _origin_check(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin", "")
            if origin:
                parsed = urlparse(origin)
                hostname = parsed.hostname or ""
                if hostname not in _allowed_hosts:
                    return JSONResponse(
                        {"error": {"code": ErrorCode.FORBIDDEN, "message": "跨域请求被拒绝"}},
                        status_code=403,
                    )
        return await call_next(request)

    # ── 健康检查 ──────────────────────────────────────────────────────
    @app.get("/api/health")
    async def health() -> JSONResponse:
        return JSONResponse(_health_check(settings, _home_dir))

    # ── 任务 ───────────────────────────────────────────────────────────
    class SubmitBody(BaseModel):
        input: str
        provider: str | None = None

    class ProviderBody(BaseModel):
        provider: str | None = None

    @app.post("/api/jobs", status_code=201)
    def create_job(body: SubmitBody) -> JSONResponse:
        try:
            provider = _parse_provider(body.provider)
            job = _manager.submit(body.input, provider)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse(job.model_dump(mode="json"), status_code=201)

    # 读写任务目录或等待任务锁的接口用 sync def，由 FastAPI 放入线程池
    @app.get("/api/jobs")
    def list_jobs(limit: int = Query(50, ge=1)) -> JSONResponse:
        jobs, total = _manager.list_page(limit)
        return JSONResponse({"jobs": [j.model_dump(mode="json") for j in jobs], "total": total})

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str) -> JSONResponse:
        try:
            job = _manager.get(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse(job.model_dump(mode="json"))

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> JSONResponse:
        try:
            job = _manager.cancel(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse(job.model_dump(mode="json"))

    @app.post("/api/jobs/{job_id}/retry")
    def retry_job(job_id: str, body: ProviderBody | None = None) -> JSONResponse:
        try:
            provider = _parse_provider(body.provider if body is not None else None)
            job = _manager.retry(job_id, provider)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse(job.model_dump(mode="json"))

    @app.post("/api/jobs/{job_id}/reanalyze", status_code=201)
    def reanalyze_job(job_id: str, body: ProviderBody | None = None) -> JSONResponse:
        try:
            provider = _parse_provider(body.provider if body is not None else None)
            job = _manager.reanalyze(job_id, provider)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse(job.model_dump(mode="json"), status_code=201)

    @app.get("/api/jobs/{job_id}/versions")
    def list_versions(job_id: str) -> JSONResponse:
        try:
            jobs = _manager.versions(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return JSONResponse({"jobs": [j.model_dump(mode="json") for j in jobs]})

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete_job(job_id: str) -> Response:
        try:
            _manager.delete(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)
        return Response(status_code=204)

    # issue 9: 改为 sync def，FastAPI 自动放入线程池
    @app.get("/api/jobs/{job_id}/report")
    def get_report(job_id: str) -> JSONResponse:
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

    # issue 9: 改为 sync def
    @app.get("/api/jobs/{job_id}/report.zip")
    def get_report_zip(job_id: str) -> Response:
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

    # ── 本地上传 ────────────────────────────────────────────────────────
    @app.post("/api/uploads", status_code=201)
    async def upload_video(request: Request) -> JSONResponse:
        """接收原始字节流上传的视频或音频文件，校验后创建任务。

        请求头：
          X-Filename: UTF-8 百分号编码的原始文件名
          Content-Length: 文件字节数（可选但浏览器上传时会携带）

        响应：201 + Job JSON；校验失败返回对应错误码。
        """
        from vidlens.models import format_timestamp

        # ── 分析模型（查询参数，先于接收数据校验）──────────────────
        try:
            provider = _parse_provider(request.query_params.get("provider"))
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)

        # ── 文件名校验 ──────────────────────────────────────────────
        raw_filename = request.headers.get("x-filename", "").strip()
        if not raw_filename:
            return _error_response(ErrorCode.INVALID_INPUT, "缺少 X-Filename 请求头，请提供文件名")

        display_name = sanitize_display_name(unquote(raw_filename, encoding="utf-8"))

        # ── 扩展名白名单 ────────────────────────────────────────────
        ext_no_dot = Path(display_name).suffix.lower().lstrip(".")
        if not ext_no_dot:
            supported = "、".join(sorted(UPLOAD_EXTENSIONS))
            return _error_response(
                ErrorCode.UNSUPPORTED_FILE,
                f"无法识别文件格式（文件名缺少扩展名），支持的格式：{supported}",
            )
        if ext_no_dot not in UPLOAD_EXTENSIONS:
            supported = "、".join(sorted(UPLOAD_EXTENSIONS))
            return _error_response(
                ErrorCode.UNSUPPORTED_FILE,
                f"不支持的文件格式 .{ext_no_dot}，支持的格式：{supported}",
            )

        max_bytes = settings.max_upload_mb * _MB

        # ── Content-Length 预检 ─────────────────────────────────────
        content_length_str = request.headers.get("content-length", "").strip()
        declared_size: int | None = None
        if content_length_str:
            try:
                declared_size = int(content_length_str)
            except ValueError:
                declared_size = None
            if declared_size is not None and declared_size < 0:
                declared_size = None  # 非法值视为未声明，磁盘预检按上限保守计算
            if declared_size is not None and declared_size > max_bytes:
                return _error_response(
                    ErrorCode.FILE_TOO_LARGE,
                    f"文件大小（{declared_size // _MB} MB）超过上限"
                    f"（{settings.max_upload_mb} MB），拒绝接收",
                )

        # ── 磁盘空间预检 ────────────────────────────────────────────
        def _check_disk() -> bool:
            settings.uploads_dir.mkdir(parents=True, exist_ok=True)
            check_size = declared_size if declared_size is not None else max_bytes
            free = shutil.disk_usage(settings.uploads_dir).free
            return free >= check_size + 64 * _MB

        has_space = await run_in_threadpool(_check_disk)
        if not has_space:
            return _error_response(
                ErrorCode.INSUFFICIENT_STORAGE,
                "磁盘剩余空间不足，无法接收上传文件",
            )

        # ── 流式写入暂存文件 ────────────────────────────────────────
        part_path = settings.uploads_dir / f"{uuid.uuid4()}.part"
        received = 0
        aborted = False

        def _open_part() -> None:
            part_path.parent.mkdir(parents=True, exist_ok=True)

        await run_in_threadpool(_open_part)

        try:
            fout = await run_in_threadpool(part_path.open, "wb")
            try:
                # 攒到 _WRITE_BATCH 字节再交给线程池写盘，避免阻塞事件循环（design D8）
                buffer = bytearray()
                try:
                    async for chunk in request.stream():
                        received += len(chunk)
                        if received > max_bytes:
                            aborted = True
                            break
                        buffer += chunk
                        if len(buffer) >= _WRITE_BATCH:
                            await run_in_threadpool(fout.write, bytes(buffer))
                            buffer.clear()
                except ClientDisconnect:
                    aborted = True
                if buffer and not aborted:
                    await run_in_threadpool(fout.write, bytes(buffer))
            finally:
                await run_in_threadpool(fout.close)
        except Exception:
            part_path.unlink(missing_ok=True)
            raise

        if aborted:
            part_path.unlink(missing_ok=True)
            if received > max_bytes:
                return _error_response(
                    ErrorCode.FILE_TOO_LARGE,
                    f"文件实际大小超过上限（{settings.max_upload_mb} MB），已中止接收",
                )
            # ClientDisconnect
            return _error_response(ErrorCode.INVALID_INPUT, "客户端断开连接，上传中止")

        if received == 0:
            part_path.unlink(missing_ok=True)
            return _error_response(ErrorCode.INVALID_INPUT, "文件内容为空，请选择有效视频文件")

        # ── ffprobe 校验（线程池）──────────────────────────────────
        try:
            probe_result = await run_in_threadpool(probe_media, part_path)
            duration = probe_result.duration_s

            # 类型以内容为准：有真实画面 → 视频；只有音轨（含封面图）→ 音频；都没有 → 拒绝
            if not probe_result.has_video and not probe_result.has_audio:
                await run_in_threadpool(part_path.unlink, True)
                return _error_response(
                    ErrorCode.UNSUPPORTED_FILE,
                    "无法识别为视频或音频，请确认文件格式正确后重新上传",
                )

            if probe_result.has_video:
                kind, max_s = "视频", settings.max_duration_s
            else:
                kind, max_s = "音频", settings.max_audio_duration_s
            if duration is not None and duration > max_s:
                await run_in_threadpool(part_path.unlink, True)
                actual = format_timestamp(duration)
                limit = format_timestamp(max_s)
                return _error_response(
                    ErrorCode.VIDEO_TOO_LONG,
                    f"{kind}时长（{actual}）超过上限（{limit}），无法处理",
                )

            # ── 创建任务（线程池中执行文件移动）──────────────────
            job = await run_in_threadpool(
                _manager.submit_upload, display_name, part_path, probe_result, provider
            )
            return JSONResponse(job.model_dump(mode="json"), status_code=201)

        except VidLensError as exc:
            await run_in_threadpool(part_path.unlink, True)
            return _error_response(exc.code, exc.message)
        except Exception:
            await run_in_threadpool(part_path.unlink, True)
            raise

    @app.get("/api/jobs/{job_id}/files/{file_path:path}")
    async def get_file(job_id: str, file_path: str) -> Response:
        try:
            _manager.get(job_id)
        except VidLensError as exc:
            return _error_response(exc.code, exc.message)

        # 只允许 frames/ 和 report/ 子目录，防止泄露 job.json/media.json。
        # 必须在 resolve 之后校验，否则 frames/../job.json 可以绕过前缀检查。
        job_dir = (settings.jobs_dir / job_id).resolve()
        allowed = (job_dir / "frames", job_dir / "report")
        try:
            target = (job_dir / file_path).resolve()
        except (OSError, RuntimeError, ValueError):
            return _error_response(ErrorCode.NOT_FOUND, "文件不存在")

        if not any(target.is_relative_to(base) for base in allowed):
            return _error_response(ErrorCode.NOT_FOUND, "文件不存在")

        if not target.is_file():
            return _error_response(ErrorCode.NOT_FOUND, "文件不存在")

        return FileResponse(str(target))

    # ── 静态页面 ───────────────────────────────────────────────────────
    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(str(_STATIC_DIR / "index.html"))

    if _STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    # ── issue 1: 全局 StarletteHTTPException → 统一错误格式 ─────────────
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code, message = _STATUS_ERROR.get(exc.status_code, (ErrorCode.INTERNAL, "服务内部错误"))
        return JSONResponse(
            {"error": {"code": code, "message": message}},
            status_code=exc.status_code,
        )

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
