"""`vidlens` 命令入口：启动只监听本机的服务。"""

import argparse
import os

from vidlens.config import HOST, Settings
from vidlens.logs import setup_logging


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
    print(f"VidLens 已启动：http://{HOST}:{settings.port}")
    uvicorn.run(create_app(settings), host=HOST, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
