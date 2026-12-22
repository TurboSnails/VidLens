"""重新分析、版本列表、删除、列表数量接口。"""

import threading
import time
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from vidlens.config import Settings
from vidlens.jobs.store import JobStore
from vidlens.models import JobStatus

from .test_app import YT_URL, FakeExporter, make_client  # noqa: F401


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


# 只限制「通过时本该立刻发生的事」的最长等待：机器负载高时放宽，通过时不变慢
WAIT_S = 30


def wait_status(client: TestClient, job_id: str, status: str = "done") -> None:
    deadline = time.monotonic() + WAIT_S
    while client.get(f"/api/jobs/{job_id}").json()["status"] != status:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    # 状态落盘后流水线还在收尾（清理视频），等它结束，否则删除会得到 409
    assert client.app.state.manager.wait_idle(timeout=WAIT_S)  # type: ignore[attr-defined]


def submit_done(client: TestClient, provider: str = "codex") -> str:
    job_id: str = client.post("/api/jobs", json={"input": YT_URL, "provider": provider}).json()[
        "id"
    ]
    wait_status(client, job_id)
    return job_id


def total(client: TestClient) -> int:
    value: int = client.get("/api/jobs").json()["total"]
    return value


def test_reanalyze_returns_201_new_queued_job(client: TestClient) -> None:
    old = submit_done(client)
    resp = client.post(f"/api/jobs/{old}/reanalyze", json={"provider": "claude"})
    assert resp.status_code == 201
    new = resp.json()
    assert new["id"] != old
    assert new["status"] == "queued"
    assert new["llm_provider"] == "claude"
    assert new["source_job_id"] == old
    wait_status(client, new["id"])

    resp = client.get(f"/api/jobs/{old}/versions")
    assert resp.status_code == 200
    assert [j["id"] for j in resp.json()["jobs"]] == [new["id"], old]


def test_reanalyze_without_body(client: TestClient) -> None:
    old = submit_done(client, "gemini")
    resp = client.post(f"/api/jobs/{old}/reanalyze")
    assert resp.status_code == 201
    assert resp.json()["llm_provider"] == "gemini"


def test_reanalyze_invalid_provider(client: TestClient) -> None:
    old = submit_done(client)
    resp = client.post(f"/api/jobs/{old}/reanalyze", json={"provider": "../../bin/sh"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "INVALID_INPUT"
    assert total(client) == 1


def test_reanalyze_and_versions_errors(client: TestClient, store: JobStore) -> None:
    missing = "20260101-000000-aaaaaa"
    assert client.post(f"/api/jobs/{missing}/reanalyze").status_code == 404
    assert client.get(f"/api/jobs/{missing}/versions").status_code == 404

    old = submit_done(client)
    (store.job_dir(old) / "transcript.json").unlink()
    resp = client.post(f"/api/jobs/{old}/reanalyze")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "INVALID_STATE"
    assert total(client) == 1


def test_delete_returns_204_then_404(client: TestClient, settings: Settings) -> None:
    job_id = submit_done(client)
    resp = client.delete(f"/api/jobs/{job_id}")
    assert resp.status_code == 204
    assert resp.content == b""
    assert not (settings.jobs_dir / job_id).exists()
    assert client.get(f"/api/jobs/{job_id}").status_code == 404
    assert client.delete(f"/api/jobs/{job_id}").status_code == 404
    assert total(client) == 0


def test_delete_queued_job_conflicts(client: TestClient, store: JobStore) -> None:
    job_id = submit_done(client)
    job = store.get(job_id)
    job.status = JobStatus.RUNNING
    store.save(job)
    resp = client.delete(f"/api/jobs/{job_id}")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "INVALID_STATE"
    assert store.job_dir(job_id).is_dir()


@pytest.mark.parametrize("path", ["%2E%2E", "..%2F..%2Fx", "%2E%2E%2F%2E%2E%2Fx"])
def test_delete_illegal_id_is_404(client: TestClient, settings: Settings, path: str) -> None:
    submit_done(client)
    before = sorted(settings.data_dir.rglob("*"))
    resp = client.delete(f"/api/jobs/{path}")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"
    assert sorted(settings.data_dir.rglob("*")) == before


@pytest.mark.parametrize("method,suffix", [("DELETE", ""), ("POST", "/reanalyze")])
def test_cross_origin_rejected(client: TestClient, method: str, suffix: str) -> None:
    job_id = submit_done(client)
    resp = client.request(
        method, f"/api/jobs/{job_id}{suffix}", headers={"Origin": "http://evil.example"}
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"
    assert total(client) == 1


def test_list_limit_and_total(client: TestClient, store: JobStore) -> None:
    from vidlens.models import Platform, ResolvedLink

    link = ResolvedLink(url=YT_URL, platform=Platform.YOUTUBE)
    for _ in range(60):
        store.create(YT_URL, link)

    default = client.get("/api/jobs").json()
    assert (len(default["jobs"]), default["total"]) == (50, 60)
    more = client.get("/api/jobs?limit=100").json()
    assert (len(more["jobs"]), more["total"]) == (60, 60)
    assert len(client.get("/api/jobs?limit=1").json()["jobs"]) == 1


@pytest.mark.parametrize("limit", ["0", "-1", "abc", "1.5", ""])
def test_list_invalid_limit(client: TestClient, limit: str) -> None:
    resp = client.get(f"/api/jobs?limit={limit}")
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "INVALID_INPUT"


@pytest.mark.parametrize("action", ["create", "cancel", "retry", "reanalyze", "delete"])
def test_waiting_for_job_lock_does_not_block_event_loop(
    settings: Settings, store: JobStore, action: str
) -> None:
    """写操作要等任务锁（重新分析在锁内复制文件），等待期间其他请求照常响应。"""
    with make_client(settings, store) as client:
        job_id = submit_done(client)
        manager = client.app.state.manager  # type: ignore[attr-defined]
        url = f"/api/jobs/{job_id}" + ("" if action == "delete" else f"/{action}")
        method = "DELETE" if action == "delete" else "POST"
        body = None
        if action == "create":
            url, body = "/api/jobs", {"input": YT_URL}
        manager._lock.acquire()
        blocked = threading.Thread(
            target=lambda: client.request(method, url, json=body), daemon=True
        )
        try:
            blocked.start()
            time.sleep(0.2)
            probe = threading.Thread(target=lambda: client.get("/api/health"), daemon=True)
            probe.start()
            probe.join(timeout=WAIT_S)
            assert not probe.is_alive()
        finally:
            manager._lock.release()
        blocked.join(timeout=WAIT_S)
        assert not blocked.is_alive()


def test_slow_job_list_does_not_block_event_loop(
    settings: Settings, store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_client(settings, store) as client:
        manager = client.app.state.manager  # type: ignore[attr-defined]
        entered, release = threading.Event(), threading.Event()

        def slow_list(limit: int) -> tuple[list[object], int]:
            entered.set()
            release.wait(timeout=5)
            return [], 0

        monkeypatch.setattr(manager, "list_page", slow_list)
        listing = threading.Thread(target=lambda: client.get("/api/jobs"), daemon=True)
        listing.start()
        try:
            assert entered.wait(timeout=5)
            probe = threading.Thread(target=lambda: client.get("/api/health"), daemon=True)
            probe.start()
            probe.join(timeout=3)
            assert not probe.is_alive()
        finally:
            release.set()
        listing.join(timeout=5)


def test_corrupt_job_json_returns_error_json(client: TestClient, store: JobStore) -> None:
    job_id = submit_done(client)
    (store.job_dir(job_id) / "job.json").write_text("{")
    resp = client.get(f"/api/jobs/{job_id}")
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "INTERNAL"
