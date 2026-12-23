"""数据目录独占锁：同一数据目录同一时间只允许一个服务。

恢复中断任务与清理残留文件都假设没有别的服务在用这个目录，所以要先取得锁。
用文件锁而不是 PID 文件：进程以任何方式结束时由系统释放，不会留下过期的锁。
"""

import contextlib
import logging
import sys
from collections.abc import Generator
from pathlib import Path

logger = logging.getLogger(__name__)

LOCK_NAME = ".lock"


class DataDirInUseError(Exception):
    """数据目录正被另一个进程使用。"""


@contextlib.contextmanager
def lock_data_dir(data_dir: Path) -> Generator[None]:
    """独占数据目录；已被占用时抛 DataDirInUseError，不等待。

    锁文件不删除：删除后重建会让两个进程锁住不同的文件。
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    # Python 打开的文件默认不被子进程继承，ffmpeg、codex 等不会占着锁
    with (data_dir / LOCK_NAME).open("a") as handle:
        if sys.platform != "win32":
            import fcntl

            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DataDirInUseError(str(data_dir)) from exc
            except OSError:
                # 个别网络文件系统不支持文件锁：退回到没有保护，不让服务起不来
                logger.warning("数据目录不支持文件锁，请勿重复启动", exc_info=True)
        yield
