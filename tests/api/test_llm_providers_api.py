"""API：创建、上传、重试时指定分析模型；健康检查列出各模型（analysis-jobs「任务的分析模型」）。"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from tests.api.test_app import YT_URL, make_client
from vidlens.config import Settings
from vidlens.errors import ErrorCode
from vidlens.jobs.store import JobStore
from vidlens.models import JobStatus, LlmProvider, Platform, ResolvedLink
from vidlens.sources.local import MediaProbe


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


# ── 创建 ─────────────────────────────────────────────────────────────────


def test_create_with_provider(client: TestClient) -> None:
    """Scenario: 创建时指定模型"""
    resp = client.post("/api/jobs", json={"input": YT_URL, "provider": "gemini"})
    assert resp.status_code == 201
    assert resp.json()["llm_provider"] == "gemini"


def test_create_default_provider(client: TestClient) -> None:
    resp = client.post("/api/jobs", json={"input": YT_URL})
    assert resp.status_code == 201
    assert resp.json()["llm_provider"] == "codex"


@pytest.mark.parametrize("bad", ["../../bin/sh", "gpt", "CODEX "])
def test_create_invalid_provider(client: TestClient, store: JobStore, bad: str) -> None:
    """Scenario: 模型取值非法（安全）：400，不创建任务"""
    resp = client.post("/api/jobs", json={"input": YT_URL, "provider": bad})
    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == ErrorCode.INVALID_INPUT
    assert "codex、gemini、claude" in err["message"]
    assert store.list() == []


# ── 上传 ─────────────────────────────────────────────────────────────────


def _probe_ok(path: Path) -> MediaProbe:
    return MediaProbe(has_video=True, has_audio=True, duration_s=10.0)


def test_upload_with_provider(settings: Settings, store: JobStore) -> None:
    """Scenario: 上传时指定模型"""
    with make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_ok):
        resp = c.post(
            "/api/uploads?provider=codex",
            content=b"fake video",
            headers={"X-Filename": "demo.mp4"},
        )
    assert resp.status_code == 201
    assert resp.json()["llm_provider"] == "codex"


def test_upload_invalid_provider(settings: Settings, store: JobStore) -> None:
    """Scenario: 模型取值非法（安全）：上传在接收数据前被拒"""
    with make_client(settings, store) as c, patch("vidlens.api.app.probe_media", _probe_ok):
        resp = c.post(
            "/api/uploads?provider=../../bin/sh",
            content=b"fake video",
            headers={"X-Filename": "demo.mp4"},
        )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.INVALID_INPUT
    assert store.list() == []
    assert not any(settings.uploads_dir.glob("*.part"))


# ── 重试 ─────────────────────────────────────────────────────────────────


def _failed_job(store: JobStore, provider: LlmProvider | None) -> str:
    job = store.create(YT_URL, ResolvedLink(url=YT_URL, platform=Platform.YOUTUBE))
    job.status = JobStatus.FAILED
    job.llm_provider = provider
    store.save(job)
    return job.id


def test_retry_with_provider(settings: Settings, store: JobStore) -> None:
    job_id = _failed_job(store, LlmProvider.CLAUDE)
    with make_client(settings, store) as c:
        resp = c.post(f"/api/jobs/{job_id}/retry", json={"provider": "codex"})
    assert resp.status_code == 200
    assert resp.json()["llm_provider"] == "codex"


def test_retry_without_body_keeps_provider(settings: Settings, store: JobStore) -> None:
    """Scenario: 重试不带请求体"""
    job_id = _failed_job(store, LlmProvider.GEMINI)
    with make_client(settings, store) as c:
        resp = c.post(f"/api/jobs/{job_id}/retry")
    assert resp.status_code == 200
    assert resp.json()["llm_provider"] == "gemini"


def test_retry_invalid_provider(settings: Settings, store: JobStore) -> None:
    job_id = _failed_job(store, LlmProvider.GEMINI)
    with make_client(settings, store) as c:
        resp = c.post(f"/api/jobs/{job_id}/retry", json={"provider": "sh"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.INVALID_INPUT
    job = store.get(job_id)
    assert job.status == JobStatus.FAILED
    assert job.llm_provider == LlmProvider.GEMINI


def test_retry_running_with_provider_invalid_state(settings: Settings, store: JobStore) -> None:
    job_id = _failed_job(store, LlmProvider.GEMINI)
    job = store.get(job_id)
    job.status = JobStatus.DONE
    store.save(job)
    with make_client(settings, store) as c:
        resp = c.post(f"/api/jobs/{job_id}/retry", json={"provider": "codex"})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == ErrorCode.INVALID_STATE


# ── 健康检查 ─────────────────────────────────────────────────────────────


def _clear_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "CODEX_API_KEY",
        "CODEX_HOME",
    ):
        monkeypatch.delenv(key, raising=False)


def _providers(data: dict[str, object]) -> dict[str, dict[str, object]]:
    items = data["llm_providers"]
    assert isinstance(items, list)
    return {p["id"]: p for p in items}


def test_health_lists_providers(
    settings: Settings, store: JobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario: 健康检查列出模型：已登录 Codex、未设置 Gemini key"""
    _clear_llm_env(monkeypatch)
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "auth.json").write_text("{}", encoding="utf-8")
    real_which = __import__("shutil").which
    monkeypatch.setattr(
        "vidlens.api.app.shutil.which",
        lambda name: "/usr/local/bin/codex" if name == "codex" else real_which(name),
    )
    with make_client(settings, store, home_dir=home) as c:
        data = c.get("/api/health").json()
    assert data["llm_provider"] == "codex"
    assert data["llm_configured"] is True
    providers = _providers(data)
    assert list(providers) == ["codex", "gemini", "claude"]
    assert providers["codex"]["configured"] is True
    assert providers["codex"]["name"] == "Codex"
    assert providers["gemini"]["configured"] is False
    assert providers["gemini"]["model"] == "gemini-3.8-flash"
    assert providers["claude"]["configured"] is False
    assert providers["claude"]["model"] == settings.model


def test_health_codex_not_logged_in(
    settings: Settings, store: JobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario: 默认模型未配置：Codex 没登录 → llm_configured 为假"""
    _clear_llm_env(monkeypatch)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("vidlens.api.app.shutil.which", lambda name: "/x/" + name)
    with make_client(settings, store, home_dir=home) as c:
        data = c.get("/api/health").json()
    assert data["llm_configured"] is False
    assert _providers(data)["codex"]["configured"] is False


def test_health_codex_missing_bin(
    settings: Settings, store: JobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("CODEX_API_KEY", "k")
    monkeypatch.setattr("vidlens.api.app.shutil.which", lambda name: None)
    with make_client(settings, store, home_dir=tmp_path) as c:
        data = c.get("/api/health").json()
    assert _providers(data)["codex"]["configured"] is False


def test_health_codex_bin_setting_and_codex_home(
    settings: Settings, store: JobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_llm_env(monkeypatch)
    codex_bin = tmp_path / "codex"
    codex_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    codex_home = tmp_path / "ch"
    codex_home.mkdir()
    (codex_home / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setattr("vidlens.api.app.shutil.which", lambda name: None)
    s = settings.model_copy(update={"codex_bin": str(codex_bin)})
    with make_client(s, store, home_dir=tmp_path) as c:
        data = c.get("/api/health").json()
    assert _providers(data)["codex"]["configured"] is True


def test_health_gemini_key(
    settings: Settings, store: JobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    s = settings.model_copy(update={"llm_provider": LlmProvider.GEMINI})
    with make_client(s, store, home_dir=tmp_path) as c:
        resp = c.get("/api/health")
    data = resp.json()
    assert data["llm_provider"] == "gemini"
    assert data["llm_configured"] is True
    assert "AIza-test" not in resp.text  # 不回显 key
