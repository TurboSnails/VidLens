"""测试 POST /api/uploads 端点与 /api/health 新字段。

Spec 场景覆盖（local-upload spec.md、analysis-jobs spec.md）：
- 上传创建任务（201 + platform=local + status=queued）
- 扩展名不支持（400 UNSUPPORTED_FILE）
- 伪装成视频（400 UNSUPPORTED_FILE，ffprobe 注入假实现）
- 超过大小上限（声明超限 → 413 FILE_TOO_LARGE）
- 累计超限（实际字节超限 → 413 FILE_TOO_LARGE）
- 超过时长上限（400 VIDEO_TOO_LONG）
- 磁盘空间不足（507 INSUFFICIENT_STORAGE）
- 跨站上传被拒（403 FORBIDDEN）
- 文件名含路径（显示名安全、数据目录外无文件）
- 中断后无残留（ClientDisconnect → .part 被删除）
- 缺少 X-Filename（400 INVALID_INPUT）
- /api/health 包含 max_upload_mb 和 upload_extensions
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "jobs"))
from conftest import (  # type: ignore[import-not-found]
    FakeAnalyzer,
    FakeFrameExtractor,
    FakeLinkParser,
    FakeReportRenderer,
    FakeTranscriber,
    FakeVideoSource,
)

from vidlens.api.app import create_app
from vidlens.config import Settings
from vidlens.errors import ErrorCode
from vidlens.jobs.manager import JobManager
from vidlens.jobs.pipeline import Pipeline
from vidlens.jobs.store import JobStore
from vidlens.sources.local import MediaProbe

_MB = 1024 * 1024


class _FakeExporter:
    def preview_html(self, markdown: str, job_id: str) -> str:
        return f"<p>{markdown}</p>"

    def zip_bytes(self, job_dir: Path) -> bytes:
        return b""


def _make_client(
    settings: Settings,
    store: JobStore,
    *,
    extra_hosts: list[str] | None = None,
) -> TestClient:
    if extra_hosts is None:
        extra_hosts = ["testserver"]
    elif "testserver" not in extra_hosts:
        extra_hosts = [*extra_hosts, "testserver"]

    pipeline = Pipeline(
        settings=settings,
        source=FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )
    manager = JobManager(
        settings=settings,
        store=store,
        pipeline=pipeline,
        link_parser=FakeLinkParser(),
    )
    app = create_app(
        settings,
        manager=manager,
        exporter=_FakeExporter(),  # type: ignore[arg-type]
        _extra_allowed_hosts=extra_hosts,
        _local_server=("testserver", 80),
    )
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(data_dir=tmp_path / "data")
    s.jobs_dir.mkdir(parents=True, exist_ok=True)
    s.uploads_dir.mkdir(parents=True, exist_ok=True)
    return s


@pytest.fixture
def store(settings: Settings) -> JobStore:
    return JobStore(settings.jobs_dir)


@pytest.fixture
def client(settings: Settings, store: JobStore) -> Generator[TestClient, None, None]:
    with _make_client(settings, store) as c:
        yield c


# ── 假 probe_media ────────────────────────────────────────────────────────


def _probe_ok(path: Path) -> MediaProbe:
    return MediaProbe(has_video=True, has_audio=True, duration_s=60.0)


def _probe_no_video(path: Path) -> MediaProbe:
    return MediaProbe(has_video=False, has_audio=False, duration_s=None)


def _probe_too_long(path: Path) -> MediaProbe:
    return MediaProbe(has_video=True, has_audio=True, duration_s=9999.0)


def _probe_audio(seconds: float | None) -> Callable[[Path], MediaProbe]:
    def _probe(path: Path) -> MediaProbe:
        return MediaProbe(has_video=False, has_audio=True, duration_s=seconds)

    return _probe


# ── 成功上传 ────────────────────────────────────────────────────────────────


def test_upload_success_201(settings: Settings, store: JobStore) -> None:
    """Scenario: 上传 mp4 成功 → 201 + platform=local"""
    # 不进入 with：工作线程不启动，任务必然停在 queued，不受执行快慢影响
    c = _make_client(settings, store)
    with patch("vidlens.api.app.probe_media", _probe_ok):
        resp = c.post(
            "/api/uploads",
            content=b"fake video content",
            headers={
                "X-Filename": "test.mp4",
                "Content-Type": "application/octet-stream",
            },
        )
    assert resp.status_code == 201
    data = resp.json()
    assert data["platform"] == "local"
    assert data["status"] == "queued"


def test_upload_success_display_name(settings: Settings, store: JobStore) -> None:
    """上传成功后 job.input = 显示文件名"""
    with _make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_ok):
        resp = c.post(
            "/api/uploads",
            content=b"fake video",
            headers={"X-Filename": "%E4%BA%A7%E5%93%81%E6%BC%94%E7%A4%BA.mp4"},  # 产品演示.mp4
        )
    assert resp.status_code == 201
    assert resp.json()["input"] == "产品演示.mp4"


# ── 缺少文件名 ───────────────────────────────────────────────────────────────


def test_upload_missing_filename(client: TestClient) -> None:
    resp = client.post(
        "/api/uploads",
        content=b"fake video",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.INVALID_INPUT


# ── 扩展名不支持 ─────────────────────────────────────────────────────────────


def test_upload_unsupported_extension(settings: Settings, store: JobStore) -> None:
    """Scenario: 扩展名不支持 → 400 UNSUPPORTED_FILE（即使内容能被探测为视频，也先按扩展名拒绝）"""
    with _make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_ok):
        resp = c.post(
            "/api/uploads",
            content=b"some data",
            headers={"X-Filename": "notes.txt"},
        )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.UNSUPPORTED_FILE


# ── 伪装成视频的文件 ────────────────────────────────────────────────────────


def test_upload_fake_video(settings: Settings, store: JobStore) -> None:
    """Scenario: 伪装成视频的文件 → 400 UNSUPPORTED_FILE（ffprobe 探测失败）"""
    with _make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_no_video):
        resp = c.post(
            "/api/uploads",
            content=b"this is not a video",
            headers={"X-Filename": "fake.mp4"},
        )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.UNSUPPORTED_FILE
    # .part 文件已被删除
    assert list(settings.uploads_dir.glob("*.part")) == []


# ── 超过大小上限（声明） ────────────────────────────────────────────────────


def test_upload_declared_size_exceeds_limit(settings: Settings, store: JobStore) -> None:
    """Scenario: 声明大小超过上限 → 413 FILE_TOO_LARGE"""
    max_bytes = settings.max_upload_mb * _MB
    with _make_client(settings, store) as c:
        resp = c.post(
            "/api/uploads",
            content=b"small data",
            headers={
                "X-Filename": "big.mp4",
                "Content-Length": str(max_bytes + 1),
            },
        )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == ErrorCode.FILE_TOO_LARGE


# ── 超过大小上限（累计） ────────────────────────────────────────────────────


def test_upload_cumulative_size_exceeds_limit(settings: Settings, store: JobStore) -> None:
    """Scenario: 实际数据超过上限（无 Content-Length）→ 413 FILE_TOO_LARGE"""
    # 使用极小的 max_upload_mb 触发限制
    tiny_settings = Settings(data_dir=settings.data_dir, max_upload_mb=0)  # 0 MB = 0 bytes max
    tiny_settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    tiny_settings.uploads_dir.mkdir(parents=True, exist_ok=True)

    with (
        _make_client(tiny_settings, JobStore(tiny_settings.jobs_dir)) as c,
        patch("vidlens.api.app.probe_media", _probe_ok),
    ):
        resp = c.post(
            "/api/uploads",
            content=b"some data that exceeds zero bytes",
            headers={"X-Filename": "video.mp4"},
        )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == ErrorCode.FILE_TOO_LARGE
    # .part 已删除
    assert list(tiny_settings.uploads_dir.glob("*.part")) == []


# ── 超过时长上限 ─────────────────────────────────────────────────────────────


def test_upload_video_too_long(settings: Settings, store: JobStore) -> None:
    """Scenario: 超过时长上限 → 400 VIDEO_TOO_LONG"""
    with _make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_too_long):
        resp = c.post(
            "/api/uploads",
            content=b"fake video",
            headers={"X-Filename": "long.mp4"},
        )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.VIDEO_TOO_LONG
    assert list(settings.uploads_dir.glob("*.part")) == []


# ── 磁盘空间不足 ─────────────────────────────────────────────────────────────


def test_upload_insufficient_storage(settings: Settings, store: JobStore) -> None:
    """Scenario: 磁盘空间不足 → 507 INSUFFICIENT_STORAGE"""
    import shutil as _shutil

    with _make_client(settings, store) as c:
        # Mock disk_usage to return very little free space
        fake_usage = _shutil.disk_usage(settings.uploads_dir)._replace(free=0)
        with patch("shutil.disk_usage", return_value=fake_usage):
            resp = c.post(
                "/api/uploads",
                content=b"fake video",
                headers={
                    "X-Filename": "video.mp4",
                    "Content-Length": str(100 * _MB),
                },
            )
    assert resp.status_code == 507
    assert resp.json()["error"]["code"] == ErrorCode.INSUFFICIENT_STORAGE


# ── 跨站上传被拒 ─────────────────────────────────────────────────────────────


def test_upload_cross_origin_rejected(settings: Settings, store: JobStore) -> None:
    """Scenario: 跨站上传 → 403 FORBIDDEN（Origin 不是本机）"""
    with _make_client(settings, store) as c:
        resp = c.post(
            "/api/uploads",
            content=b"fake video",
            headers={
                "X-Filename": "video.mp4",
                "Origin": "https://evil.example.com",
            },
        )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == ErrorCode.FORBIDDEN


# ── 文件名含路径（路径安全）────────────────────────────────────────────────


def test_upload_path_traversal_safe(settings: Settings, store: JobStore) -> None:
    """Scenario: 文件名含路径 → 显示名只保留最后一段，数据目录外无文件"""
    with _make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_ok):
        resp = c.post(
            "/api/uploads",
            content=b"fake video content",
            headers={
                "X-Filename": "..%2F..%2Fetc%2Fpasswd.mp4",  # ../../etc/passwd.mp4
            },
        )
    assert resp.status_code == 201
    data = resp.json()
    # 显示名只含最后一段
    assert data["input"] == "passwd.mp4"
    # etc/passwd 不存在
    assert not Path("/etc/passwd.mp4").exists()


# ── 空文件体 ────────────────────────────────────────────────────────────────


def test_upload_empty_body(settings: Settings, store: JobStore) -> None:
    with _make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_ok):
        resp = c.post(
            "/api/uploads",
            content=b"",
            headers={"X-Filename": "video.mp4"},
        )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.INVALID_INPUT


# ── /api/health 新字段 ───────────────────────────────────────────────────────


def test_health_has_upload_fields(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert "max_upload_mb" in data
    assert data["max_upload_mb"] == 2048
    assert "upload_extensions" in data
    assert isinstance(data["upload_extensions"], list)
    assert "mp4" in data["upload_extensions"]


# ── 分批写盘与中断清理 ───────────────────────────────────────────────────────


def test_upload_multi_batch_content_intact(settings: Settings, store: JobStore) -> None:
    """超过写盘批量（4 MB）的上传按字节原样落盘到任务目录。"""
    payload = bytes(range(256)) * (9 * _MB // 256) + b"tail-bytes"
    # 默认任务完成后会删除上传副本，保留它以免与流水线抢时间
    settings = settings.model_copy(update={"keep_video": True})
    with _make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_ok):
        resp = c.post("/api/uploads", content=payload, headers={"X-Filename": "big.mp4"})
    assert resp.status_code == 201
    job_id = resp.json()["id"]
    saved = list((settings.jobs_dir / job_id / "upload").glob("source.*"))
    assert len(saved) == 1
    assert saved[0].read_bytes() == payload
    assert list(settings.uploads_dir.glob("*.part")) == []


def _asgi_post(
    app: object, headers: list[tuple[bytes, bytes]], messages: list[dict[str, object]]
) -> int:
    """绕过 HTTP 客户端直接驱动 ASGI 应用（用于断开连接、异常请求头等场景），返回状态码。"""
    import asyncio

    sent: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/uploads",
        "raw_path": b"/api/uploads",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver"), *headers],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    asyncio.run(app(scope, receive, send))  # type: ignore[operator]
    start = next(m for m in sent if m["type"] == "http.response.start")
    status = start["status"]
    assert isinstance(status, int)
    return status


def test_upload_client_disconnect_leaves_no_part(settings: Settings, store: JobStore) -> None:
    """Scenario: 中断后无残留 —— 客户端中途断开，暂存的 .part 被删除。"""
    app = _make_client(settings, store).app
    messages: list[dict[str, object]] = [
        {"type": "http.request", "body": b"x" * (5 * _MB), "more_body": True},
        {"type": "http.disconnect"},
    ]
    with patch("vidlens.api.app.probe_media", _probe_ok):
        status = _asgi_post(app, [(b"x-filename", b"cut.mp4")], messages)

    assert status == 400
    assert list(settings.uploads_dir.glob("*.part")) == []
    assert store.list() == []


def test_upload_negative_content_length_uses_conservative_disk_check(
    settings: Settings, store: JobStore
) -> None:
    """非法的负数 Content-Length 视为未声明：磁盘预检按上限计算，空间不足时仍返回 507。"""
    import shutil as _shutil

    app = _make_client(settings, store).app
    fake_usage = _shutil.disk_usage(settings.uploads_dir)._replace(free=100 * _MB)
    with patch("shutil.disk_usage", return_value=fake_usage):
        status = _asgi_post(
            app,
            [(b"x-filename", b"video.mp4"), (b"content-length", b"-1")],
            [{"type": "http.request", "body": b"data", "more_body": False}],
        )
    assert status == 507
    assert list(settings.uploads_dir.glob("*.part")) == []


def test_upload_filename_without_extension(client: TestClient) -> None:
    """文件名清洗后没有扩展名 → 400 UNSUPPORTED_FILE，提示缺少扩展名。"""
    resp = client.post("/api/uploads", content=b"data", headers={"X-Filename": "%00%01"})
    assert resp.status_code == 400
    body = resp.json()["error"]
    assert body["code"] == ErrorCode.UNSUPPORTED_FILE
    assert "扩展名" in body["message"]


# ── add-audio-upload ────────────────────────────────────────────────────────


def _post(c: TestClient, name: str, body: bytes = b"fake media") -> object:
    from urllib.parse import quote

    return c.post("/api/uploads", content=body, headers={"X-Filename": quote(name)})


def test_upload_audio_success(settings: Settings, store: JobStore) -> None:
    """Scenario: 上传 mp3 成功 → 201，本地文件、标题去扩展名、标记纯音频"""
    with (
        _make_client(settings, store) as c,
        patch("vidlens.api.app.probe_media", _probe_audio(3000.0)),
    ):
        resp = _post(c, "播客第 12 期.mp3")
    assert resp.status_code == 201  # type: ignore[attr-defined]
    data = resp.json()  # type: ignore[attr-defined]
    assert data["platform"] == "local"
    assert data["meta"]["title"] == "播客第 12 期"
    assert data["meta"]["audio_only"] is True
    assert data["meta"]["duration_s"] == 3000.0


def test_upload_video_not_audio_only(settings: Settings, store: JobStore) -> None:
    """Scenario: 视频文件不受影响 → audio_only 为假"""
    with _make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_ok):
        resp = _post(c, "产品演示.mp4")
    assert resp.status_code == 201  # type: ignore[attr-defined]
    assert resp.json()["meta"]["audio_only"] is False  # type: ignore[attr-defined]


def test_upload_audio_only_mp4_treated_as_audio(settings: Settings, store: JobStore) -> None:
    """Scenario: 只有音轨的视频容器 → 按音频处理，适用音频上限（90 分钟可上传）"""
    with (
        _make_client(settings, store) as c,
        patch("vidlens.api.app.probe_media", _probe_audio(5400.0)),
    ):
        resp = _post(c, "录屏只有声音.mp4")
    assert resp.status_code == 201  # type: ignore[attr-defined]
    assert resp.json()["meta"]["audio_only"] is True  # type: ignore[attr-defined]


def test_upload_long_audio_allowed(settings: Settings, store: JobStore) -> None:
    """Scenario: 长音频不受视频上限限制（90 分钟音频，视频上限 30 分钟）"""
    with (
        _make_client(settings, store) as c,
        patch("vidlens.api.app.probe_media", _probe_audio(5400.0)),
    ):
        resp = _post(c, "会议录音.m4a")
    assert resp.status_code == 201  # type: ignore[attr-defined]


def test_upload_audio_too_long(settings: Settings, store: JobStore) -> None:
    """Scenario: 音频超过时长上限 → 400 VIDEO_TOO_LONG，说明写明音频时长，不建任务"""
    with (
        _make_client(settings, store) as c,
        patch("vidlens.api.app.probe_media", _probe_audio(9000.0)),
    ):
        resp = _post(c, "长播客.mp3")
    assert resp.status_code == 400  # type: ignore[attr-defined]
    body = resp.json()["error"]  # type: ignore[attr-defined]
    assert body["code"] == ErrorCode.VIDEO_TOO_LONG
    assert body["message"] == "音频时长（2:30:00）超过上限（2:00:00），无法处理"
    assert list(settings.uploads_dir.glob("*.part")) == []
    assert not any(settings.jobs_dir.iterdir())


def test_upload_fake_audio(settings: Settings, store: JobStore) -> None:
    """Scenario: 伪装成音频的文件 → 400 UNSUPPORTED_FILE，删除已接收数据，不建任务"""
    with _make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_no_video):
        resp = _post(c, "fake.mp3", b"this is not audio")
    assert resp.status_code == 400  # type: ignore[attr-defined]
    body = resp.json()["error"]  # type: ignore[attr-defined]
    assert body["code"] == ErrorCode.UNSUPPORTED_FILE
    assert "视频或音频" in body["message"]
    assert list(settings.uploads_dir.glob("*.part")) == []
    assert not any(settings.jobs_dir.iterdir())


def test_upload_docx_rejected_lists_audio_formats(client: TestClient) -> None:
    """Scenario: 扩展名不支持 → 提示中包含视频与音频格式"""
    resp = _post(client, "会议纪要.docx")
    assert resp.status_code == 400  # type: ignore[attr-defined]
    body = resp.json()["error"]  # type: ignore[attr-defined]
    assert body["code"] == ErrorCode.UNSUPPORTED_FILE
    assert "mp3" in body["message"] and "mp4" in body["message"]


def test_health_lists_audio_upload_fields(client: TestClient) -> None:
    data = client.get("/api/health").json()
    assert "mp3" in data["upload_extensions"] and "mp4" in data["upload_extensions"]
    assert data["upload_extensions"] == sorted(data["upload_extensions"])
    assert data["max_audio_duration_s"] == 7200
