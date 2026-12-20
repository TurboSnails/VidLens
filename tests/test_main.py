"""启动入口：本机端口与远程端口同时监听（remote-access「经 Tailscale 远程访问」）。"""

from __future__ import annotations

import functools
import socket
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from tests.api.test_app import FakeExporter, make_manager
from vidlens.__main__ import build_server
from vidlens.api.app import create_app
from vidlens.api.remote import RemoteStatus
from vidlens.config import Settings
from vidlens.jobs.store import JobStore

REMOTE_HOST = "mac.tail1234.ts.net"
ME = "me@example.com"
YT_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@pytest.fixture
def ports() -> tuple[int, int]:
    return _free_port(), _free_port()


def _settings(tmp_path: Path, port: int, **remote: str) -> Settings:
    s = Settings(data_dir=tmp_path / "data", port=port, **remote)
    s.jobs_dir.mkdir(parents=True, exist_ok=True)
    return s


def _factory(settings: Settings) -> Callable[..., object]:
    manager = make_manager(settings, JobStore(settings.jobs_dir))
    return functools.partial(create_app, manager=manager, exporter=FakeExporter())


@contextmanager
def _running(settings: Settings) -> Iterator[tuple[list[socket.socket], RemoteStatus]]:
    server, sockets, status = build_server(settings, _factory(settings))  # type: ignore[arg-type]
    thread = threading.Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "服务未能启动"
        time.sleep(0.02)
    try:
        yield sockets, status
    finally:
        server.should_exit = True
        thread.join(10)
        for sock in sockets:
            sock.close()


@pytest.fixture
def remote_server(
    tmp_path: Path, ports: tuple[int, int]
) -> Generator[tuple[int, int, RemoteStatus], None, None]:
    local_port, remote_port = ports
    s = _settings(
        tmp_path,
        local_port,
        remote_port=str(remote_port),
        remote_host=REMOTE_HOST,
        remote_users=ME,
    )
    with _running(s) as (sockets, status):
        assert [sock.getsockname() for sock in sockets] == [
            ("127.0.0.1", local_port),
            ("127.0.0.1", remote_port),
        ]
        yield local_port, remote_port, status


def test_both_ports_share_one_queue(remote_server: tuple[int, int, RemoteStatus]) -> None:
    """Scenario: 手机提交链接 / 本机访问不变 —— 两个端口共用同一任务队列。"""
    local_port, remote_port, status = remote_server
    assert status.enabled
    local = f"http://127.0.0.1:{local_port}"
    remote = f"http://127.0.0.1:{remote_port}"
    me = {"host": REMOTE_HOST, "tailscale-user-login": ME}

    assert httpx.get(f"{local}/api/health").status_code == 200
    assert httpx.get(f"{remote}/api/health", headers={"host": REMOTE_HOST}).status_code == 403
    health = httpx.get(f"{remote}/api/health", headers=me)
    assert health.status_code == 200
    assert health.json()["remote"] == {
        "enabled": True,
        "url": f"https://{REMOTE_HOST}",
        "error": None,
    }

    created = httpx.post(
        f"{remote}/api/jobs",
        json={"input": YT_URL},
        headers={**me, "origin": f"https://{REMOTE_HOST}"},
    )
    assert created.status_code == 201
    jobs = httpx.get(f"{local}/api/jobs").json()["jobs"]
    assert [j["id"] for j in jobs] == [created.json()["id"]]


def test_local_port_rejects_identity_spoof_on_other_host(
    remote_server: tuple[int, int, RemoteStatus],
) -> None:
    """本机端口只认 127.0.0.1 / localhost：带 ts.net Host 也不行。"""
    local_port, _, _ = remote_server
    resp = httpx.get(
        f"http://127.0.0.1:{local_port}/api/health",
        headers={"host": REMOTE_HOST, "tailscale-user-login": ME},
    )
    assert resp.status_code == 400


def test_remote_port_busy(tmp_path: Path, ports: tuple[int, int]) -> None:
    """Scenario: 远程端口被占用 —— 本机端口可用，remote.error 说明原因。"""
    local_port, remote_port = ports
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", remote_port))
    blocker.listen()
    try:
        s = _settings(
            tmp_path,
            local_port,
            remote_port=str(remote_port),
            remote_host=REMOTE_HOST,
            remote_users=ME,
        )
        with _running(s) as (sockets, _status):
            assert len(sockets) == 1
            body = httpx.get(f"http://127.0.0.1:{local_port}/api/health").json()
    finally:
        blocker.close()
    assert body["remote"]["enabled"] is False
    assert str(remote_port) in body["remote"]["error"]


@pytest.mark.parametrize(
    "remote",
    [
        {"remote_host": REMOTE_HOST},  # 未配置账号
        {"remote_host": REMOTE_HOST, "remote_users": ME, "remote_port": "SAME"},
    ],
)
def test_invalid_remote_config_keeps_local(
    tmp_path: Path, ports: tuple[int, int], remote: dict[str, str]
) -> None:
    """Scenario: 未配置账号 —— 不开启远程端口，本机端口照常可用。"""
    local_port, _ = ports
    if remote.get("remote_port") == "SAME":
        remote = {**remote, "remote_port": str(local_port)}
    with _running(_settings(tmp_path, local_port, **remote)) as (sockets, status):
        assert len(sockets) == 1
        resp = httpx.get(f"http://127.0.0.1:{local_port}/api/health")
    assert resp.status_code == 200
    assert resp.json()["remote"]["enabled"] is False
    assert resp.json()["remote"]["error"]
    assert status.error


def test_local_only_by_default(tmp_path: Path, ports: tuple[int, int]) -> None:
    local_port, _ = ports
    with _running(_settings(tmp_path, local_port)) as (sockets, status):
        assert [sock.getsockname() for sock in sockets] == [("127.0.0.1", local_port)]
        assert httpx.get(f"http://127.0.0.1:{local_port}/").status_code == 200
    assert status == RemoteStatus()


def test_local_port_busy_fails(tmp_path: Path, ports: tuple[int, int]) -> None:
    local_port, _ = ports
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", local_port))
    blocker.listen()
    try:
        with pytest.raises(OSError):
            build_server(_settings(tmp_path, local_port), _factory(_settings(tmp_path, local_port)))  # type: ignore[arg-type]
    finally:
        blocker.close()
