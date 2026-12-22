"""运行日志配置：vidlens 输出 INFO 及以上，第三方库只输出警告与错误，两者同样脱敏；
另过滤网页轮询产生的访问记录。

不改任何日志器的级别去放出第三方 INFO / DEBUG（可能带有请求地址或密钥）。
"""

import copy
import errno
import logging
import re
import socket
import ssl
import traceback
from types import TracebackType

_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
# 链接在空白、引号与中文标点处结束；宁可多遮，不可漏遮
_URL = re.compile(r"""https?://[^\s"'<>，。；、（）「」【】]+""", re.IGNORECASE)
# yt-dlp 错误里的「[提取器] 编号: 」：平台加编号即可还原链接。
# 只认本项目放行的提取器，以免误伤其他方括号文本
_EXTRACTOR_ID = re.compile(
    r"(\[(?:youtube|twitter|bilibili|douyin|vidlens)(?::[\w:.+-]*)?\] )[^\s:]+(?=:(?:\s|$))",
    re.IGNORECASE,
)
# 这些 OSError 子类的编号不是 errno
_FOREIGN_ERRNO = (socket.gaierror, socket.herror, ssl.SSLError)
_POLLED = re.compile(r"/api/jobs(/[^/]+)?|/api/health|/static/.*")


class RedactingFormatter(logging.Formatter):
    """日志脱敏，对所有 vidlens 模块生效。

    - 消息只写首行：外部命令的多行 stderr 可能带视频元数据，重要字段要放在多行内容之前；
    - traceback 只写调用栈与异常类型名（OSError 另写 errno 名）：异常文本可能带标题、链接或转写；
    - 把视频编号和链接替换为占位，链接放最后；
    - 格式化失败时只写固定说明，不让标准库把原始参数打印出来。
    """

    def __init__(self) -> None:
        super().__init__(_FORMAT)

    def format(self, record: logging.LogRecord) -> str:
        try:
            return self._redacted(record)
        except Exception as exc:
            return (
                f"{self.formatTime(record)} {record.levelname} {record.name} "
                f"日志格式化失败（{type(exc).__name__}），"
                f"调用位置 {record.pathname}:{record.lineno}"
            )

    def _redacted(self, record: logging.LogRecord) -> str:
        # 用副本：不改写其他处理器看到的记录，也不复用它们缓存的 traceback 文本
        safe = copy.copy(record)
        safe.msg = record.getMessage().partition("\n")[0].rstrip("\r")
        safe.args = None
        safe.exc_text = None
        text = _EXTRACTOR_ID.sub(r"\1<编号>", super().format(safe))
        return _URL.sub("<链接>", text)

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        parts: list[str] = []
        seen: set[int] = set()
        current = ei[1]
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            frames = "".join(traceback.format_tb(current.__traceback__))
            name = type(current).__name__
            if isinstance(current, OSError) and not isinstance(current, _FOREIGN_ERRNO):
                code = errno.errorcode.get(current.errno or 0)
                if code:
                    name = f"{name}({code})"
            parts.append(f"{frames}{name}")
            context = None if current.__suppress_context__ else current.__context__
            current = current.__cause__ or context
        return "\n由以下异常引发：\n".join(parts)


class _Handler(logging.StreamHandler):  # type: ignore[type-arg]
    """本模块添加的处理器，用类型识别以免重复添加。"""


class _PollingFilter(logging.Filter):
    """丢弃轮询的成功读取；失败的请求与写操作照常记录。"""

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn 访问日志参数：(客户端, 方法, 带查询串的路径, HTTP 版本, 状态码)
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return True
        _, method, path, _, status = args
        if method not in ("GET", "HEAD") or not isinstance(status, int) or status >= 400:
            return True
        return _POLLED.fullmatch(str(path).partition("?")[0]) is None


# uvicorn.run 按自己的 dictConfig 重配日志时只换处理器，日志器上的过滤器会保留
_POLLING_FILTER = _PollingFilter()


def _add_handler(logger: logging.Logger, level: int = logging.NOTSET) -> None:
    if not any(isinstance(h, _Handler) for h in logger.handlers):
        handler = _Handler()
        handler.setLevel(level)
        handler.setFormatter(RedactingFormatter())
        logger.addHandler(handler)


def _drop_library_handlers() -> None:
    """huggingface_hub 导入时自带写标准错误的处理器，摘掉后它的警告只走 root。"""
    try:
        import huggingface_hub.utils.logging  # noqa: F401 — 先导入，之后它不会再添加
    except Exception:  # 该库损坏只应影响转写，不应让服务无法启动
        return

    library = logging.getLogger("huggingface_hub")
    for handler in library.handlers[:]:
        library.removeHandler(handler)


def _redact_uvicorn() -> None:
    """uvicorn 不向 root 传递，单独脱敏：接口未处理异常的文本可能带标题。

    改它的默认日志配置（启动时才应用），不依赖以哪种方式启动服务。
    """
    from uvicorn.config import LOGGING_CONFIG

    formatters = LOGGING_CONFIG["formatters"]
    formatters["default"] = {"()": RedactingFormatter}
    formatters["access"]["fmt"] = (
        '%(asctime)s %(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s'
    )


def setup_logging() -> None:
    """配置标准错误输出；可重复调用。"""
    logger = logging.getLogger("vidlens")
    _add_handler(logger)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    # 第三方的警告与错误：代替 Python 兜底输出（无时间、不脱敏）。root 级别保持不变
    _add_handler(logging.getLogger(), logging.WARNING)
    _drop_library_handlers()
    _redact_uvicorn()
    # addFilter 对同一实例自动去重
    logging.getLogger("uvicorn.access").addFilter(_POLLING_FILTER)
