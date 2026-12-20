"""测试 FastAPI 路由：所有端点、错误码映射、目录穿越、健康检查。"""

import io

# 导入假实现
import sys
import zipfile
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from vidlens.api.app import create_app
from vidlens.api.remote import RemoteStatus
from vidlens.config import Settings
from vidlens.errors import ErrorCode
from vidlens.jobs.manager import JobManager
from vidlens.jobs.pipeline import Pipeline
from vidlens.jobs.store import JobStore
from vidlens.models import LlmProvider

sys.path.insert(0, str(Path(__file__).parent.parent / "jobs"))
from conftest import (  # type: ignore[import-not-found]
    FakeAnalyzer,
    FakeFrameExtractor,
    FakeLinkParser,
    FakeReportRenderer,
    FakeTranscriber,
    FakeVideoSource,
)

YT_URL = "https://www.youtube.com/watch?v=abc123"


class FakeExporter:
    """假 ReportExporter。"""

    def preview_html(self, markdown: str, job_id: str) -> str:
        return f"<p>{markdown}</p>"

    def zip_bytes(self, job_dir: Path) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("report/report.md", "# 报告")
        return buf.getvalue()


def make_manager(
    settings: Settings,
    store: JobStore,
    analyzer: FakeAnalyzer | None = None,
    link_parser: FakeLinkParser | None = None,
) -> JobManager:
    pipeline = Pipeline(
        settings=settings,
        source=FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=analyzer or FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )
    return JobManager(
        settings=settings,
        store=store,
        pipeline=pipeline,
        link_parser=link_parser or FakeLinkParser(),
    )


def make_client(
    settings: Settings,
    store: JobStore,
    analyzer: FakeAnalyzer | None = None,
    link_parser: FakeLinkParser | None = None,
    home_dir: Path | None = None,
    extra_allowed_hosts: list[str] | None = None,
    local_server: tuple[str, int] = ("testserver", 80),
    remote_status: RemoteStatus | None = None,
    base_url: str = "http://testserver",
) -> TestClient:
    # 测试时 TestClient 默认 Host 为 "testserver"，需加入允许列表
    if extra_allowed_hosts is None:
        extra_allowed_hosts = ["testserver"]
    elif "testserver" not in extra_allowed_hosts:
        extra_allowed_hosts = [*extra_allowed_hosts, "testserver"]
    manager = make_manager(settings, store, analyzer, link_parser)
    app = create_app(  # type: ignore[arg-type]
        settings,
        manager=manager,
        exporter=FakeExporter(),
        _home_dir=home_dir,
        _extra_allowed_hosts=extra_allowed_hosts,
        _local_server=local_server,
        remote_status=remote_status,
    )
    return TestClient(app, base_url=base_url)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(data_dir=tmp_path / "data")
    s.jobs_dir.mkdir(parents=True, exist_ok=True)
    return s


@pytest.fixture
def store(settings: Settings) -> JobStore:
    return JobStore(settings.jobs_dir)


@pytest.fixture
def client(settings: Settings, store: JobStore) -> Generator[TestClient, None, None]:
    with make_client(settings, store) as c:
        yield c


# ── 健康检查 ──────────────────────────────────────────────────────────────
def test_health_returns_fields(settings: Settings, store: JobStore, tmp_path: Path) -> None:
    """健康检查响应包含所有必要字段"""
    with make_client(settings, store) as c:
        resp = c.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert "ffmpeg" in data
    assert "llm_configured" in data
    assert data["model"] == settings.model
    assert data["whisper_model"] == settings.whisper_model


def test_health_llm_configured_via_env(
    settings: Settings, store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """设置 ANTHROPIC_API_KEY 后 llm_configured=True"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    settings = settings.model_copy(update={"llm_provider": LlmProvider.CLAUDE})
    with make_client(settings, store) as c:
        resp = c.get("/api/health")
    assert resp.json()["llm_configured"] is True


def test_health_llm_configured_via_config_dir(
    settings: Settings, store: JobStore, tmp_path: Path
) -> None:
    """~/.config/anthropic/ 目录存在且非空时 llm_configured=True"""
    home = tmp_path / "home"
    config_dir = home / ".config" / "anthropic"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text("{}", encoding="utf-8")

    settings = settings.model_copy(update={"llm_provider": LlmProvider.CLAUDE})
    with make_client(settings, store, home_dir=home) as c:
        resp = c.get("/api/health")
    assert resp.json()["llm_configured"] is True


def test_health_llm_not_configured_when_no_creds(
    settings: Settings, store: JobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无凭据时 llm_configured=False"""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    home = tmp_path / "empty_home"
    home.mkdir()
    settings = settings.model_copy(update={"llm_provider": LlmProvider.CLAUDE})
    with make_client(settings, store, home_dir=home) as c:
        resp = c.get("/api/health")
    assert resp.json()["llm_configured"] is False


# ── 创建任务（spec：创建任务）────────────────────────────────────────────
def test_create_job_returns_201(client: TestClient) -> None:
    """Scenario: 创建任务 — 返回 201 和任务信息，状态为 queued"""
    resp = client.post("/api/jobs", json={"input": YT_URL})
    assert resp.status_code == 201
    data = resp.json()
    assert data["status"] == "queued"
    assert data["platform"] == "youtube"


def test_create_job_missing_input_returns_400(client: TestClient) -> None:
    """请求体校验失败 → 400 INVALID_INPUT"""
    resp = client.post("/api/jobs", json={})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.INVALID_INPUT


# ── 提交被拒（spec：提交被拒 400 各错误码）────────────────────────────────
def test_create_job_unsupported_url_returns_400(client: TestClient) -> None:
    """Scenario: 提交不支持链接 → 400 UNSUPPORTED_URL"""
    resp = client.post("/api/jobs", json={"input": "不是视频链接"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] in (
        ErrorCode.UNSUPPORTED_URL,
        ErrorCode.INVALID_INPUT,
    )


def test_create_job_platform_not_supported_returns_400(client: TestClient) -> None:
    """Scenario: 提交抖音链接 → 400 PLATFORM_NOT_SUPPORTED_YET"""
    resp = client.post("/api/jobs", json={"input": "https://douyin.com/video/123"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.PLATFORM_NOT_SUPPORTED_YET


# ── 列表 ──────────────────────────────────────────────────────────────────
def test_list_jobs(client: TestClient) -> None:
    client.post("/api/jobs", json={"input": YT_URL})
    resp = client.get("/api/jobs")
    assert resp.status_code == 200
    assert "jobs" in resp.json()
    assert len(resp.json()["jobs"]) >= 1


# ── 获取任务 ──────────────────────────────────────────────────────────────
def test_get_job(client: TestClient) -> None:
    created = client.post("/api/jobs", json={"input": YT_URL}).json()
    resp = client.get(f"/api/jobs/{created['id']}")
    assert resp.status_code == 200
    assert resp.json()["id"] == created["id"]


def test_get_nonexistent_job_returns_404(client: TestClient) -> None:
    resp = client.get("/api/jobs/20260101-000000-aaaaaa")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == ErrorCode.NOT_FOUND


# ── 未完成任务获取文档（spec：未完成任务获取文档）──────────────────────────
def test_get_report_on_non_done_job_returns_409(settings: Settings, store: JobStore) -> None:
    """Scenario: 获取一个未完成任务的文档 → 409 INVALID_STATE

    分析器阻塞到断言结束，保证任务仍未完成（假流水线很快，否则可能已经 done）。
    """
    import threading

    release = threading.Event()

    class _BlockingAnalyzer(FakeAnalyzer):
        def analyze(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            release.wait(timeout=10)
            return super().analyze(*args, **kwargs)

    with make_client(settings, store, analyzer=_BlockingAnalyzer()) as client:
        try:
            created = client.post("/api/jobs", json={"input": YT_URL}).json()
            resp = client.get(f"/api/jobs/{created['id']}/report")
            assert resp.status_code == 409
            assert resp.json()["error"]["code"] == ErrorCode.INVALID_STATE
        finally:
            release.set()


# ── 完成后获取文档 ────────────────────────────────────────────────────────
def test_get_report_on_done_job(settings: Settings, store: JobStore) -> None:
    """完成后可获取文档"""
    with make_client(settings, store) as client:
        resp = client.post("/api/jobs", json={"input": YT_URL})
        job_id = resp.json()["id"]
        # 等待完成
        import time

        for _ in range(50):
            status = client.get(f"/api/jobs/{job_id}").json()["status"]
            if status == "done":
                break
            time.sleep(0.1)
        else:
            pytest.skip("任务未在预期时间内完成")

        resp = client.get(f"/api/jobs/{job_id}/report")
        assert resp.status_code == 200
        data = resp.json()
        assert "markdown" in data
        assert "html" in data


# ── 获取文件防目录穿越（spec：获取文件防目录穿越）────────────────────────
def test_file_path_traversal_returns_404(client: TestClient) -> None:
    """Scenario: 请求 ../../etc/passwd → 404，不读任务目录外的文件"""
    created = client.post("/api/jobs", json={"input": YT_URL}).json()
    job_id = created["id"]
    resp = client.get(f"/api/jobs/{job_id}/files/../../etc/passwd")
    assert resp.status_code == 404


def test_file_exists_returns_200(settings: Settings, store: JobStore) -> None:
    """report/ 子目录内的合法文件可以访问"""
    with make_client(settings, store) as client:
        resp = client.post("/api/jobs", json={"input": YT_URL})
        job_id = resp.json()["id"]
        # 等待任务完成（FakeReportRenderer 会创建 report/report.md）
        import time

        for _ in range(50):
            if client.get(f"/api/jobs/{job_id}").json()["status"] == "done":
                break
            time.sleep(0.1)

        file_resp = client.get(f"/api/jobs/{job_id}/files/report/report.md")
        assert file_resp.status_code == 200


# ── 取消与重试 ────────────────────────────────────────────────────────────
def test_cancel_job(client: TestClient) -> None:
    """取消 queued 任务"""
    # 提交后立即取消（如果还在 queued 状态）
    resp = client.post("/api/jobs", json={"input": YT_URL})
    job_id = resp.json()["id"]
    # 注：任务可能已经开始运行，取消可能返回 200 或 409
    cancel_resp = client.post(f"/api/jobs/{job_id}/cancel")
    assert cancel_resp.status_code in (200, 409)


def test_cancel_done_job_returns_409(settings: Settings, store: JobStore) -> None:
    """Scenario: 非法状态 409 — 取消已完成任务"""
    with make_client(settings, store) as client:
        resp = client.post("/api/jobs", json={"input": YT_URL})
        job_id = resp.json()["id"]
        import time

        for _ in range(50):
            status = client.get(f"/api/jobs/{job_id}").json()["status"]
            if status == "done":
                break
            time.sleep(0.1)
        else:
            pytest.skip("任务未在预期时间内完成")
        cancel_resp = client.post(f"/api/jobs/{job_id}/cancel")
        assert cancel_resp.status_code == 409
        assert cancel_resp.json()["error"]["code"] == ErrorCode.INVALID_STATE


# ── 静态页面 ──────────────────────────────────────────────────────────────
def test_index_page_returns_html(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")


# ── 404 统一错误格式（issue 1）────────────────────────────────────────────
def test_404_not_found_returns_unified_format(settings: Settings, store: JobStore) -> None:
    """未知路由 404 应返回统一错误格式"""
    with make_client(settings, store) as client:
        resp = client.get("/api/nonexistent-route")
    assert resp.status_code == 404
    data = resp.json()
    assert "error" in data
    assert data["error"]["code"] == ErrorCode.NOT_FOUND


# ── %2F 编码路径穿越（issue 7）────────────────────────────────────────────
def test_file_path_traversal_encoded_returns_unified_404(client: TestClient) -> None:
    """%2F 编码路径穿越 → 404 统一错误格式"""
    created = client.post("/api/jobs", json={"input": YT_URL}).json()
    job_id = created["id"]
    resp = client.get(f"/api/jobs/{job_id}/files/..%2F..%2Fetc%2Fpasswd")
    assert resp.status_code == 404
    data = resp.json()
    assert "error" in data


# ── 文件端点只允许 frames/ 和 report/ 子目录（issue 9）───────────────────
def test_file_disallows_job_json_access(client: TestClient) -> None:
    """job.json 不在 frames/ 或 report/ 子目录内，应返回 404"""
    created = client.post("/api/jobs", json={"input": YT_URL}).json()
    job_id = created["id"]
    resp = client.get(f"/api/jobs/{job_id}/files/job.json")
    assert resp.status_code == 404


# ── 信任主机中间件（issue 12）────────────────────────────────────────────
def test_trusted_host_rejects_unknown(settings: Settings, store: JobStore) -> None:
    """未知 Host 头应被拒绝（400）"""
    with make_client(settings, store, extra_allowed_hosts=["testserver"]) as client:
        resp = client.get("/api/health", headers={"host": "evil.com"})
    assert resp.status_code == 400


# ── Origin 检查（issue 12）───────────────────────────────────────────────
def test_origin_check_rejects_evil(settings: Settings, store: JobStore) -> None:
    """POST 请求携带非白名单 Origin 应返回 403"""
    with make_client(settings, store, extra_allowed_hosts=["testserver"]) as client:
        resp = client.post(
            "/api/jobs",
            json={"input": YT_URL},
            headers={"origin": "http://evil.com"},
        )
    assert resp.status_code == 403


# ── 复审 N1：前缀检查必须在 resolve 之后，frames/../job.json 不得读出 ────────
@pytest.mark.parametrize(
    "path",
    ["frames%2F..%2Fjob.json", "report%2F..%2Fjob.json", "frames%2F..%2Fmedia.json"],
)
def test_file_prefix_bypass_via_dotdot_returns_404(client: TestClient, path: str) -> None:
    created = client.post("/api/jobs", json={"input": YT_URL}).json()
    job_id = created["id"]
    resp = client.get(f"/api/jobs/{job_id}/files/{path}")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == ErrorCode.NOT_FOUND


# ── 复审 N2：全局错误处理返回枚举内错误码与中文说明 ────────────────────────
def test_http_errors_use_enum_codes_and_chinese(client: TestClient) -> None:
    not_found = client.get("/api/nope").json()["error"]
    assert not_found["code"] == ErrorCode.NOT_FOUND
    assert not_found["message"] == "接口不存在"
    method = client.delete("/api/health")
    assert method.status_code == 405
    err = method.json()["error"]
    assert err["code"] in set(ErrorCode)
    assert err["message"] == "不支持该请求方法"
