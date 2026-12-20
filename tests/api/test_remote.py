"""远程访问：身份校验、按端口的 Host / Origin、响应头（remote-access 规范）。

TestClient 的 scope["server"] 来自 base_url：本机端口测试把它设为本机套接字，
远程测试用 ts.net 地址，模拟经 Tailscale Serve 转发到远程端口的请求。
"""

from __future__ import annotations

import logging
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.api.test_app import YT_URL, make_client
from vidlens.api.remote import RateLimitedAudit, RemoteStatus, resolve_remote
from vidlens.config import Settings
from vidlens.errors import ErrorCode
from vidlens.jobs.store import JobStore

REMOTE_HOST = "mac.tail1234.ts.net"
REMOTE_URL = f"https://{REMOTE_HOST}"
ME = "me@example.com"


@pytest.fixture
def remote_settings(tmp_path: Path) -> Settings:
    s = Settings(
        data_dir=tmp_path / "data",
        remote_port="8775",
        remote_host=REMOTE_HOST,
        remote_users="Me@Example.com, other-me@example.com",
    )
    s.jobs_dir.mkdir(parents=True, exist_ok=True)
    return s


@pytest.fixture
def plain_settings(tmp_path: Path) -> Settings:
    """未配置远程访问。"""
    s = Settings(data_dir=tmp_path / "plain")
    s.jobs_dir.mkdir(parents=True, exist_ok=True)
    return s


@pytest.fixture
def plain(plain_settings: Settings) -> Generator[TestClient, None, None]:
    with make_client(plain_settings, JobStore(plain_settings.jobs_dir)) as c:
        yield c


@pytest.fixture
def remote_store(remote_settings: Settings) -> JobStore:
    return JobStore(remote_settings.jobs_dir)


@pytest.fixture
def remote(remote_settings: Settings, remote_store: JobStore) -> Generator[TestClient, None, None]:
    """经 Tailscale 转发到远程端口的客户端（scope["server"] 不是本机套接字）。"""
    with make_client(
        remote_settings, remote_store, local_server=("127.0.0.1", 8765), base_url=REMOTE_URL
    ) as c:
        yield c


@pytest.fixture
def local(remote_settings: Settings, remote_store: JobStore) -> Generator[TestClient, None, None]:
    """本机端口的客户端（开启了远程访问配置）。"""
    with make_client(remote_settings, remote_store) as c:
        yield c


def _me(**extra: str) -> dict[str, str]:
    return {"tailscale-user-login": ME, **extra}


def _write_headers(**extra: str) -> dict[str, str]:
    return _me(origin=REMOTE_URL, **extra)


# ── 配置解析 ─────────────────────────────────────────────────────────────
def test_resolve_not_configured() -> None:
    assert resolve_remote(Settings()) == (None, None)


def test_resolve_valid() -> None:
    config, error = resolve_remote(
        Settings(remote_host="Mac.Tail1.ts.net", remote_users=" A@x.com ,b@y.com,, ")
    )
    assert error is None
    assert config is not None
    assert config.port == 8775
    assert config.host == "mac.tail1.ts.net"
    assert config.users == frozenset({"a@x.com", "b@y.com"})
    assert config.url == "https://mac.tail1.ts.net"


@pytest.mark.parametrize(
    ("kwargs", "fragment"),
    [
        ({"remote_host": REMOTE_HOST}, "VIDLENS_REMOTE_USERS"),
        ({"remote_host": REMOTE_HOST, "remote_users": " , "}, "VIDLENS_REMOTE_USERS"),
        ({"remote_users": ME}, "VIDLENS_REMOTE_HOST"),
        ({"remote_users": ME, "remote_host": "bad host"}, "VIDLENS_REMOTE_HOST"),
        ({"remote_users": "a b@x.com", "remote_host": REMOTE_HOST}, "VIDLENS_REMOTE_USERS"),
        ({"remote_users": ME, "remote_host": REMOTE_HOST, "remote_port": "abc"}, "端口"),
        ({"remote_users": ME, "remote_host": REMOTE_HOST, "remote_port": "70000"}, "端口"),
        ({"remote_users": ME, "remote_host": REMOTE_HOST, "remote_port": "8765"}, "端口"),
    ],
)
def test_resolve_invalid(kwargs: dict[str, str], fragment: str) -> None:
    """Scenario: 未配置账号 —— 配置不完整或不合法时不开启远程，给出原因，不抛异常。"""
    config, error = resolve_remote(Settings(**kwargs))
    assert config is None
    assert error is not None and fragment in error


def test_from_env_tolerates_bad_remote_port() -> None:
    """远程配置有误不能让服务起不来：from_env 不对远程项做转换。"""
    s = Settings.from_env({"VIDLENS_REMOTE_PORT": "abc", "VIDLENS_REMOTE_USERS": ME})
    assert s.remote_port == "abc"
    assert s.remote_users == ME


# ── 本机端口 ─────────────────────────────────────────────────────────────
def test_local_needs_no_identity(local: TestClient) -> None:
    """Scenario: 本机访问不变。"""
    assert local.get("/api/health").status_code == 200
    resp = local.post("/api/jobs", json={"input": YT_URL})
    assert resp.status_code == 201


def test_local_rejects_cross_site_write(local: TestClient) -> None:
    resp = local.post("/api/jobs", json={"input": YT_URL}, headers={"origin": "http://evil.com"})
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == ErrorCode.FORBIDDEN


def test_local_rejects_remote_host(local: TestClient) -> None:
    """本机端口只认 127.0.0.1 / localhost（及测试主机），不认 ts.net 域名。"""
    assert local.get("/api/health", headers={"host": REMOTE_HOST}).status_code == 400


# ── 远程身份校验 ─────────────────────────────────────────────────────────
def test_remote_own_account(remote: TestClient) -> None:
    """Scenario: 本人账号（大小写不敏感）。"""
    resp = remote.get("/api/health", headers={"tailscale-user-login": "Me@Example.com"})
    assert resp.status_code == 200
    resp = remote.post("/api/jobs", json={"input": YT_URL}, headers=_write_headers())
    assert resp.status_code == 201
    assert len(remote.get("/api/jobs", headers=_me()).json()["jobs"]) == 1


def test_remote_other_account(remote: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    """Scenario: 其他账号（安全）。"""
    with caplog.at_level(logging.WARNING, logger="vidlens.access"):
        resp = remote.post(
            "/api/jobs",
            json={"input": YT_URL},
            headers={"tailscale-user-login": "guest@example.com", "origin": REMOTE_URL},
        )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == ErrorCode.FORBIDDEN
    assert "guest@example.com" not in resp.text  # 不回显
    assert remote.get("/api/jobs", headers=_me()).json()["jobs"] == []
    assert "not_allowed" in caplog.text


@pytest.mark.parametrize("path", ["/", "/static/app.js", "/api/health", "/api/nope", "/nope"])
def test_remote_no_identity(remote: TestClient, path: str) -> None:
    """Scenario: 没有身份头（安全）—— 页面、静态文件、健康检查与不存在的路径都 403。"""
    resp = remote.get(path)
    assert resp.status_code == 403


def test_remote_403_format(remote: TestClient) -> None:
    api = remote.get("/api/health")
    assert api.json()["error"]["code"] == ErrorCode.FORBIDDEN
    page = remote.get("/")
    assert page.headers["content-type"].startswith("text/plain")


def test_remote_multiple_identity(remote: TestClient) -> None:
    """Scenario: 多个身份头（安全）。"""
    resp = remote.get(
        "/api/health",
        headers=[("tailscale-user-login", ME), ("tailscale-user-login", ME)],
    )
    assert resp.status_code == 403


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        f"{ME},guest@example.com",
        f"{ME}.evil",
        f"x{ME}",
        "me @example.com",
        "me@example.com\x07",
        "=?utf-8?q?broken",
        "=?nosuchcharset?q?me@example.com?=",
        "=?utf-8?q?m=C3=A9@example.com?=",  # 非 ASCII
    ],
)
def test_remote_bad_identity(remote: TestClient, value: str) -> None:
    """Scenario: 身份值异常（安全）。"""
    resp = remote.get("/api/health", headers={"tailscale-user-login": value})
    assert resp.status_code == 403


def test_unicode_casefold_does_not_match(tmp_path: Path) -> None:
    """K（U+212A 开尔文符号）小写后是 k：不能因此冒充 kate@example.com。"""
    s = Settings(data_dir=tmp_path / "d", remote_host=REMOTE_HOST, remote_users="kate@example.com")
    s.jobs_dir.mkdir(parents=True)
    with make_client(
        s, JobStore(s.jobs_dir), local_server=("127.0.0.1", 8765), base_url=REMOTE_URL
    ) as c:
        resp = c.get(
            "/api/health",
            headers={"tailscale-user-login": "=?utf-8?q?=E2=84=AAate@example.com?="},
        )
    assert resp.status_code == 403


def test_remote_rfc2047_identity(tmp_path: Path) -> None:
    """以 =? 开头的值按 RFC 2047 解码后比较（允许名单只接受 ASCII 账号）。"""
    s = Settings(data_dir=tmp_path / "d", remote_host=REMOTE_HOST, remote_users=ME)
    s.jobs_dir.mkdir(parents=True)
    with make_client(
        s, JobStore(s.jobs_dir), local_server=("127.0.0.1", 8765), base_url=REMOTE_URL
    ) as c:
        resp = c.get(
            "/api/health",
            headers={"tailscale-user-login": "=?utf-8?q?me=40example.com?="},
        )
    assert resp.status_code == 200


def test_unknown_server_requires_identity(plain_settings: Settings) -> None:
    """Scenario: 未知套接字默认要求身份（安全）—— 未开启远程时也拒绝。"""
    store = JobStore(plain_settings.jobs_dir)
    with make_client(plain_settings, store, local_server=("127.0.0.1", 8765)) as c:
        assert c.get("/api/health").status_code == 403
        assert c.get("/api/health", headers=_me()).status_code == 403


def test_remote_rejects_websocket(remote: TestClient) -> None:
    """Scenario: websocket（安全）。"""
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect), remote.websocket_connect("/ws", headers=_me()):
        pass


# ── 远程端口的来源与嵌入限制 ─────────────────────────────────────────────
def test_remote_cross_site_write(remote: TestClient) -> None:
    """Scenario: 其他网站借手机身份发请求（安全）。"""
    resp = remote.post(
        "/api/jobs", json={"input": YT_URL}, headers=_me(origin="https://evil.example.com")
    )
    assert resp.status_code == 403
    assert remote.get("/api/jobs", headers=_me()).json()["jobs"] == []


@pytest.mark.parametrize("origin", [f"{REMOTE_URL}:8443", f"http://{REMOTE_HOST}", "null"])
def test_remote_origin_must_match_exactly(remote: TestClient, origin: str) -> None:
    """Scenario: 同域名不同端口（安全）。"""
    resp = remote.post("/api/jobs", json={"input": YT_URL}, headers=_me(origin=origin))
    assert resp.status_code == 403


def test_remote_write_without_origin(remote: TestClient) -> None:
    """Scenario: 没有 Origin（安全）；带 Sec-Fetch-Site: same-origin 则放行。"""
    resp = remote.post("/api/jobs", json={"input": YT_URL}, headers=_me())
    assert resp.status_code == 403
    resp = remote.post(
        "/api/jobs", json={"input": YT_URL}, headers=_me(**{"sec-fetch-site": "cross-site"})
    )
    assert resp.status_code == 403
    resp = remote.post(
        "/api/jobs", json={"input": YT_URL}, headers=_me(**{"sec-fetch-site": "same-origin"})
    )
    assert resp.status_code == 201


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "evil.example.com"])
def test_remote_wrong_host(remote: TestClient, host: str) -> None:
    """Scenario: 远程端口的 Host 不对（安全）。"""
    assert remote.get("/api/health", headers=_me(host=host)).status_code == 400


def test_remote_host_with_port(remote: TestClient) -> None:
    assert remote.get("/api/health", headers=_me(host=f"{REMOTE_HOST}:443")).status_code == 200


@pytest.mark.parametrize("client_name", ["local", "remote"])
def test_frame_and_cache_headers(client_name: str, request: pytest.FixtureRequest) -> None:
    """Scenario: 被嵌入页面（安全）；API 禁止缓存。"""
    c: TestClient = request.getfixturevalue(client_name)
    page = c.get("/", headers=_me())
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["content-security-policy"] == "frame-ancestors 'none'"
    api = c.get("/api/health", headers=_me())
    assert api.headers["x-frame-options"] == "DENY"
    assert api.headers["cache-control"] == "no-store"
    denied = c.get("/api/health", headers={"host": "evil.example.com"})
    assert denied.headers["x-frame-options"] == "DENY"


# ── 状态与审计 ───────────────────────────────────────────────────────────
def test_health_remote_status(remote_settings: Settings, remote_store: JobStore) -> None:
    """Scenario: 查看状态。"""
    status = RemoteStatus(enabled=True, url=REMOTE_URL)
    with make_client(remote_settings, remote_store, remote_status=status) as c:
        body = c.get("/api/health").json()
    assert body["remote"] == {"enabled": True, "url": REMOTE_URL, "error": None}


def test_health_remote_default(local: TestClient, plain: TestClient) -> None:
    """未由启动入口传入状态时：已配置 → 未监听；未配置 → 关闭且无错误。"""
    assert local.get("/api/health").json()["remote"] == {
        "enabled": False,
        "url": REMOTE_URL,
        "error": None,
    }
    assert plain.get("/api/health").json()["remote"] == {
        "enabled": False,
        "url": None,
        "error": None,
    }


def test_audit_rate_limited(caplog: pytest.LogCaptureFixture) -> None:
    now = [0.0]
    audit = RateLimitedAudit(limit=3, window_s=60, clock=lambda: now[0])
    with caplog.at_level(logging.WARNING, logger="vidlens.access"):
        for _ in range(10):
            audit.deny("no_identity", "GET", "/", None, None)
        assert len(caplog.records) == 3
        now[0] = 61
        audit.deny("no_identity", "GET", "/", None, None)
    assert "7" in caplog.records[-2].getMessage()  # 汇报被省略的条数
    assert len(caplog.records) == 5
