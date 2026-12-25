"""`vidlens` 命令入口：启动只监听本机的服务。

开启远程访问（remote-access）时，同一进程、同一应用再监听一个本机远程端口，
供 Tailscale Serve 转发；远程端口配置有误或无法监听时只关闭远程端口。
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

from vidlens.config import HOST, Settings
from vidlens.instance_lock import DataDirInUseError, lock_data_dir
from vidlens.logs import setup_logging

if TYPE_CHECKING:
    import uvicorn
    from starlette.types import ASGIApp

    from vidlens.api.remote import RemoteStatus

    AppFactory = Callable[..., ASGIApp]


# 停止时等待未完成请求的秒数。不设上限时，一个没断开的连接就会让旧进程一直占着数据目录，
# 重启后的新进程起不来
SHUTDOWN_WAIT_S = 3


def bind_local(port: int) -> socket.socket:
    """在 127.0.0.1 上绑定并监听；失败抛 OSError。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.listen(2048)
    except OSError:
        sock.close()
        raise
    return sock


def build_server(
    settings: Settings,
    app_factory: AppFactory | None = None,
) -> tuple[uvicorn.Server, list[socket.socket], RemoteStatus]:
    """绑定本机端口（必须成功）与远程端口（可失败），返回待运行的服务。"""
    import uvicorn

    from vidlens.api.remote import RemoteStatus, resolve_remote

    if app_factory is None:
        from vidlens.api.app import create_app

        app_factory = create_app

    remote, error = resolve_remote(settings)
    status = RemoteStatus(url=remote.url if remote else None, error=error)

    local_sock = bind_local(settings.port)
    sockets = [local_sock]
    if remote is not None:
        try:
            sockets.append(bind_local(remote.port))
            status.enabled = True
        except OSError as exc:
            status.error = f"远程端口 {remote.port} 无法监听（{exc.strerror or exc}）"

    host, port = local_sock.getsockname()[:2]
    app = app_factory(settings, remote_status=status, _local_server=(host, port))
    config = uvicorn.Config(app, log_level="info", timeout_graceful_shutdown=SHUTDOWN_WAIT_S)
    return uvicorn.Server(config), sockets, status


def serve(settings: Settings) -> None:
    """绑定端口并运行到停止；调用方须已独占数据目录。"""
    try:
        server, sockets, status = build_server(settings)
    except OSError as exc:
        print(f"无法监听 {HOST}:{settings.port}：{exc.strerror or exc}", file=sys.stderr)
        sys.exit(1)

    print(f"VidLens 已启动：http://{HOST}:{settings.port}", flush=True)
    if status.enabled and len(sockets) > 1:
        remote_port = sockets[1].getsockname()[1]
        print(f"远程访问已开启：{status.url}（转发到 http://{HOST}:{remote_port}）", flush=True)
    elif status.error:
        print(f"远程访问未开启：{status.error}", file=sys.stderr, flush=True)
    server.run(sockets=sockets)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="vidlens",
        description="VidLens（视镜）本机服务：在浏览器中粘贴视频链接，生成图文分析文档。",
    )
    parser.add_argument("--port", type=int, help="监听端口（默认 8765，或 VIDLENS_PORT）")
    args = parser.parse_args(argv)

    settings = Settings.from_env(os.environ)
    if args.port is not None:
        settings = settings.model_copy(update={"port": args.port})

    setup_logging()
    try:
        with lock_data_dir(settings.data_dir):
            serve(settings)
    except DataDirInUseError as exc:
        sys.exit(
            f"数据目录 {exc} 正在被另一个 VidLens 使用，本次未启动。"
            "请直接使用已在运行的服务，或先停止它；"
            "要同时运行两个，请用 VIDLENS_DATA_DIR 指定另一个目录。"
        )


if __name__ == "__main__":
    main()
