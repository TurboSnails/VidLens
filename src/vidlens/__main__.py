"""`vidlens` 命令入口：启动只监听本机的服务。"""

import argparse
import os
import sys

from vidlens.config import HOST, Settings
from vidlens.instance_lock import DataDirInUseError, lock_data_dir
from vidlens.logs import setup_logging

# 停止时等待未完成请求的秒数。不设上限时，一个没断开的连接就会让旧进程一直占着数据目录，
# 重启后的新进程起不来
SHUTDOWN_WAIT_S = 3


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

    import uvicorn

    from vidlens.api.app import create_app

    setup_logging()
    try:
        with lock_data_dir(settings.data_dir):
            print(f"VidLens 已启动：http://{HOST}:{settings.port}")
            uvicorn.run(
                create_app(settings),
                host=HOST,
                port=settings.port,
                log_level="info",
                timeout_graceful_shutdown=SHUTDOWN_WAIT_S,
            )
    except DataDirInUseError as exc:
        sys.exit(
            f"数据目录 {exc} 正在被另一个 VidLens 使用，本次未启动。"
            "请直接使用已在运行的服务，或先停止它；"
            "要同时运行两个，请用 VIDLENS_DATA_DIR 指定另一个目录。"
        )


if __name__ == "__main__":
    main()
