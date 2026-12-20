"""远程访问（经 Tailscale Serve）的访问控制：最外层的纯 ASGI 中间件。

判断方向是「失败即拒绝」：只有 scope["server"] 等于实际绑定的本机端口套接字的请求
按本机规则处理；其余一律视为远程请求，要求 Tailscale 注入的本人身份（design.md D1–D3）。
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from email.errors import HeaderParseError
from email.header import decode_header, make_header
from typing import Any
from urllib.parse import urlparse

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from vidlens.config import Settings
from vidlens.errors import ErrorCode

DEFAULT_REMOTE_PORT = 8775
LOCAL_HOSTS = ("127.0.0.1", "localhost")
IDENTITY_HEADER = b"tailscale-user-login"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
_USER_RE = re.compile(r"^[a-z0-9._%+@-]+$")

_logger = logging.getLogger("vidlens.access")


# ── 配置 ─────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class RemoteConfig:
    port: int
    host: str  # 小写，不含端口
    users: frozenset[str]  # 小写

    @property
    def url(self) -> str:
        return f"https://{self.host}"


@dataclass
class RemoteStatus:
    """远程端口的运行状态，供 /api/health 显示。"""

    enabled: bool = False
    url: str | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "url": self.url, "error": self.error}


def resolve_remote(settings: Settings) -> tuple[RemoteConfig | None, str | None]:
    """校验远程配置。返回 (配置, None)、(None, 中文原因) 或 (None, None)（未配置）。"""
    port_raw = (settings.remote_port or "").strip()
    host = (settings.remote_host or "").strip().lower()
    users_raw = (settings.remote_users or "").strip()
    if not (port_raw or host or users_raw):
        return None, None

    if not host:
        return None, "未配置这台 Mac 的 Tailscale 域名（VIDLENS_REMOTE_HOST）"
    if not _HOST_RE.match(host):
        return None, "VIDLENS_REMOTE_HOST 不是合法的域名"

    users = frozenset(u.strip().lower() for u in users_raw.split(",") if u.strip())
    if not users:
        return None, "未配置允许访问的 Tailscale 账号（VIDLENS_REMOTE_USERS）"
    if any(not _USER_RE.match(u) for u in users):
        return None, "VIDLENS_REMOTE_USERS 中有不合法的账号"

    port = DEFAULT_REMOTE_PORT
    if port_raw:
        try:
            port = int(port_raw)
        except ValueError:
            return None, "远程端口 VIDLENS_REMOTE_PORT 必须是整数"
    if not 1 <= port <= 65535:
        return None, "远程端口 VIDLENS_REMOTE_PORT 超出范围"
    if port == settings.port:
        return None, "远程端口不能与本机端口相同"
    return RemoteConfig(port=port, host=host, users=users), None


# ── 身份 ─────────────────────────────────────────────────────────────────
def check_identity(values: list[bytes], users: frozenset[str]) -> str | None:
    """校验 Tailscale-User-Login 的全部取值；通过返回 None，否则返回原因类别。"""
    if not values:
        return "no_identity"
    if len(values) > 1:
        return "multiple_identity"
    login = _decode_login(values[0])
    if login is None:
        return "bad_identity"
    if login not in users:
        return "not_allowed"
    return None


def _decode_login(raw: bytes) -> str | None:
    value = raw.decode("latin-1")
    if value.startswith("=?"):
        try:
            value = str(make_header(decode_header(value)))
        except (HeaderParseError, LookupError, UnicodeError, ValueError):
            return None
        if "=?" in value:  # 未能完整解码
            return None
    value = value.strip()
    if not value or any(c == "," or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        return None
    # 只接受 ASCII：否则 Unicode 小写折叠（如 U+212A → k）可能让别的账号与名单相等
    if not value.isascii() or not _USER_RE.fullmatch(value.lower()):
        return None
    return value.lower()


def _decoded_login_for_log(values: list[bytes]) -> str:
    return values[0].decode("latin-1")[:200] if values else ""


# ── 审计日志 ─────────────────────────────────────────────────────────────
@dataclass
class RateLimitedAudit:
    """拒绝记录：同类原因每个时间窗口最多 limit 条，超出只计数，下个窗口汇报。"""

    limit: int = 20
    window_s: float = 60.0
    clock: Callable[[], float] = time.monotonic
    _windows: dict[str, tuple[float, int, int]] = field(default_factory=dict)

    def deny(
        self,
        reason: str,
        method: str,
        path: str,
        client: str | None,
        account: str | None,
    ) -> None:
        now = self.clock()
        start, logged, dropped = self._windows.get(reason, (now, 0, 0))
        if now - start >= self.window_s:
            if dropped:
                _logger.warning("远程访问拒绝 reason=%s：上一分钟另有 %d 条未记录", reason, dropped)
            start, logged, dropped = now, 0, 0
        if logged >= self.limit:
            self._windows[reason] = (start, logged, dropped + 1)
            return
        self._windows[reason] = (start, logged + 1, dropped)
        _logger.warning(
            "远程访问拒绝 reason=%s method=%s path=%r client=%s%s",
            reason,
            method,
            path[:200],
            client or "-",
            f" account={account!r}" if account is not None else "",
        )


# ── 中间件 ───────────────────────────────────────────────────────────────
def _headers(scope: Scope, name: bytes) -> list[bytes]:
    return [v for k, v in scope["headers"] if k == name]


def _hostname(values: list[bytes]) -> str | None:
    if len(values) != 1:
        return None
    host = values[0].decode("latin-1").strip().lower()
    if host.startswith("["):
        return None
    return host.split(":", 1)[0]


class AccessGuard:
    """本机端口：Host 白名单 + 跨站写请求检查（与原有行为相同）。
    远程端口：本人身份 + 只认 Tailscale 域名 + 写请求 Origin 完整匹配。
    所有响应禁止被嵌入，/api/ 响应禁止缓存。"""

    def __init__(
        self,
        app: ASGIApp,
        *,
        local_server: tuple[str, int],
        local_hosts: Iterable[str],
        remote: RemoteConfig | None,
        audit: RateLimitedAudit | None = None,
    ) -> None:
        self.app = app
        self.local_server = local_server
        self.local_hosts = frozenset(h.lower() for h in local_hosts)
        self.remote = remote
        self.audit = audit or RateLimitedAudit()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        server = scope.get("server")
        is_local = server is not None and (server[0], server[1]) == self.local_server
        send = self._with_headers(scope, send)

        if is_local:
            if _hostname(_headers(scope, b"host")) not in self.local_hosts:
                await self._reject(scope, receive, send, 400, "Invalid host header")
                return
            if scope["type"] == "http" and scope["method"] not in _SAFE_METHODS:
                origins = _headers(scope, b"origin")
                if origins:
                    hostname = urlparse(origins[0].decode("latin-1")).hostname or ""
                    if hostname not in self.local_hosts:
                        await self._reject(scope, receive, send, 403, "跨域请求被拒绝")
                        return
            await self.app(scope, receive, send)
            return

        reason = self._remote_denial(scope)
        if reason is not None:
            client = scope.get("client")
            values = _headers(scope, IDENTITY_HEADER)
            self.audit.deny(
                reason,
                scope.get("method", "WEBSOCKET"),
                scope.get("path", ""),
                client[0] if client else None,
                _decoded_login_for_log(values) if reason == "not_allowed" else None,
            )
            if reason == "bad_host":
                await self._reject(scope, receive, send, 400, "Invalid host header")
            elif reason == "bad_origin":
                await self._reject(scope, receive, send, 403, "跨站请求被拒绝")
            else:
                await self._reject(scope, receive, send, 403, "只允许本人的 Tailscale 账号访问")
            return
        await self.app(scope, receive, send)

    def _remote_denial(self, scope: Scope) -> str | None:
        if scope["type"] != "http":
            return "websocket"
        if self.remote is None:
            return "remote_disabled"
        reason = check_identity(_headers(scope, IDENTITY_HEADER), self.remote.users)
        if reason is not None:
            return reason
        if _hostname(_headers(scope, b"host")) != self.remote.host:
            return "bad_host"
        if scope["method"] not in _SAFE_METHODS:
            origins = _headers(scope, b"origin")
            if origins:
                if len(origins) != 1 or origins[0].decode("latin-1").lower() != self.remote.url:
                    return "bad_origin"
            elif _headers(scope, b"sec-fetch-site") != [b"same-origin"]:
                return "bad_origin"
        return None

    @staticmethod
    def _with_headers(scope: Scope, send: Send) -> Send:
        is_api = scope.get("path", "").startswith("/api/")

        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in (b"x-frame-options", b"cache-control")
                    or (k.lower() == b"cache-control" and not is_api)
                ]
                headers.append((b"x-frame-options", b"DENY"))
                if not any(k.lower() == b"content-security-policy" for k, _ in headers):
                    headers.append((b"content-security-policy", b"frame-ancestors 'none'"))
                if is_api:
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        return wrapped

    @staticmethod
    async def _reject(
        scope: Scope,
        receive: Receive,
        send: Send,
        status: int,
        message: str,
    ) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope.get("path", "").startswith("/api/") and status == 403:
            body = json.dumps(
                {"error": {"code": ErrorCode.FORBIDDEN, "message": message}}, ensure_ascii=False
            ).encode()
            content_type = b"application/json"
        else:
            body = message.encode()
            content_type = b"text/plain; charset=utf-8"
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", content_type),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
