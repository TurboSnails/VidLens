"""运行日志：只配置 vidlens 日志器、链接打码、过滤轮询产生的访问记录。"""

import errno
import io
import logging
import re
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from vidlens.config import Settings
from vidlens.logs import setup_logging


def _remove_own_root_handlers() -> None:
    root = logging.getLogger()
    for handler in root.handlers[:]:
        if type(handler).__module__ == "vidlens.logs":
            root.removeHandler(handler)


@pytest.fixture(autouse=True)
def isolated_loggers() -> Iterator[None]:
    """从干净的日志器开始；用例结束后还原，避免影响其他测试的 caplog。"""
    names = ["vidlens", "uvicorn.access", "huggingface_hub"]
    loggers = [logging.getLogger(name) for name in names]
    saved = [(x, x.handlers[:], x.filters[:], x.level, x.propagate) for x in loggers]
    for x in loggers[:2]:
        x.handlers = []
        x.filters = []
    _remove_own_root_handlers()
    yield
    _remove_own_root_handlers()
    for x, handlers, filters, level, propagate in saved:
        x.handlers = handlers
        x.filters = filters
        x.setLevel(level)
        x.propagate = propagate


def test_info_goes_to_stderr_with_time_level_and_module(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging()

    logging.getLogger("vidlens.jobs.pipeline").info("任务开始")

    assert re.fullmatch(
        r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} INFO vidlens\.jobs\.pipeline 任务开始\n",
        capsys.readouterr().err,
    )


def test_repeated_setup_does_not_duplicate_lines(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging()
    setup_logging()

    logging.getLogger("vidlens.x").info("只一行")

    assert capsys.readouterr().err.count("只一行") == 1
    assert len(logging.getLogger("uvicorn.access").filters) == 1


def test_third_party_info_hidden_warning_formatted_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = logging.getLogger()
    level = root.level
    third = logging.getLogger("google_genai.models")

    setup_logging()
    setup_logging()
    logging.getLogger("httpx").info("GET https://api.example.com/?key=secret")
    third.debug("secret")
    third.warning("两个 key 都设置了，见 https://api.example.com/?key=secret")
    logging.getLogger("vidlens.x").warning("本项目警告")

    err = capsys.readouterr().err
    assert root.level == level
    assert logging.getLogger("vidlens").propagate is False
    assert "secret" not in err
    assert re.fullmatch(
        r"\S+ \S+ WARNING google_genai\.models 两个 key 都设置了，见 <链接>\n"
        r"\S+ \S+ WARNING vidlens\.x 本项目警告\n",
        err,
    )


def test_third_party_info_stays_hidden_even_if_library_lowers_its_level(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging()
    third = logging.getLogger("chatty_library")
    third.setLevel(logging.DEBUG)

    third.info("不该出现")

    assert "不该出现" not in capsys.readouterr().err


def test_huggingface_own_handler_removed_so_warning_written_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """huggingface_hub 导入时自带处理器，不摘掉就会原样再写一份"""
    import huggingface_hub.utils.logging  # noqa: F401

    library = logging.getLogger("huggingface_hub")

    setup_logging()
    logging.getLogger("huggingface_hub.file_download").warning("下载 https://hf.co/x 较慢")

    assert library.handlers == []
    assert capsys.readouterr().err.count("下载 <链接> 较慢") == 1


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        # 代理指向死端口实测到的各平台形式
        ("ERROR: [youtube] SECRETvid01: Unable", "ERROR: [youtube] <编号>: Unable"),
        ("ERROR: [twitter] 1234567890123456789: Unable", "ERROR: [twitter] <编号>: Unable"),
        ("ERROR: [vidlens:douyin] 7234567890123456789: U", "ERROR: [vidlens:douyin] <编号>: U"),
        ("ERROR: [vidlens:douyin] SECRETd: Unable", "ERROR: [vidlens:douyin] <编号>: Unable"),
        ("ERROR: [BiliBili] 1SECRET123: Unable", "ERROR: [BiliBili] <编号>: Unable"),
        ("ERROR: [vidlens:bilibili-short] SECRETb: U", "ERROR: [vidlens:bilibili-short] <编号>: U"),
        ("[youtube:tab] -abc_DEF: Unable", "[youtube:tab] <编号>: Unable"),
    ],
)
def test_video_ids_in_extractor_errors_replaced(
    capsys: pytest.CaptureFixture[str], written: str, expected: str
) -> None:
    setup_logging()

    logging.getLogger("vidlens.sources.ytdlp").warning("失败：%s", written)

    assert capsys.readouterr().err.endswith(f"失败：{expected}\n")


@pytest.mark.parametrize(
    "text",
    [
        "任务开始：id=20261222-134411-t3up71 平台=x 模型=Codex",
        "时间 2026-12-22 17:44:11,198: 完成",
        "[Errno 61] Connection refused",
        "[ctranslate2] [thread 1] [warning] Tip: use int8",
        "[mov,mp4,m4a @ 0x1] moov atom not found",
        "阶段[analyzing]：完成",
    ],
)
def test_other_bracket_text_untouched(capsys: pytest.CaptureFixture[str], text: str) -> None:
    setup_logging()

    logging.getLogger("vidlens.x").warning(text)

    assert capsys.readouterr().err.endswith(f"{text}\n")


@pytest.mark.parametrize(
    ("error", "written"),
    [
        (OSError(errno.ENOSPC, "秘密" + "标题"), "OSError(ENOSPC)"),
        (FileNotFoundError(errno.ENOENT, "秘密" + "标题"), "FileNotFoundError(ENOENT)"),
        (OSError("秘密" + "标题"), "OSError"),
        # 解析错误的编号不是 errno，不能套用 errno 名
        (socket.gaierror(8, "秘密" + "标题"), "gaierror"),
    ],
)
def test_oserror_writes_errno_name(
    capsys: pytest.CaptureFixture[str], error: OSError, written: str
) -> None:
    setup_logging()

    try:
        raise error
    except OSError:
        logging.getLogger("vidlens.x").exception("写盘失败")

    err = capsys.readouterr().err
    assert err.splitlines()[-1] == written
    assert "秘密标题" not in err


def test_format_failure_never_writes_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    """占位符与参数不匹配时，标准库默认会把原始参数写到标准错误"""
    setup_logging()

    logging.getLogger("vidlens.x").warning("数量 %d", "https://youtu.be/abc 秘密标题")

    err = capsys.readouterr().err
    assert "秘密标题" not in err
    assert "youtu" not in err
    assert re.search(
        r"WARNING vidlens\.x 日志格式化失败（TypeError），调用位置 .*test_logs\.py:\d+", err
    )


def test_links_replaced_in_messages_and_tracebacks(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging()
    log = logging.getLogger("vidlens.sources.ytdlp")

    log.warning("失败（%s），稍后重试", "ERROR: https://youtu.be/abc123?t=1")
    try:
        # 源码行本身带链接：traceback 里也要打码
        raise RuntimeError("打不开 HTTP://v.douyin.com/xyz/")
    except RuntimeError:
        log.warning("清理失败", exc_info=True)

    out = capsys.readouterr().err
    assert "youtu.be" not in out
    assert "douyin" not in out
    assert "失败（ERROR: <链接>），稍后重试" in out
    assert 'raise RuntimeError("打不开 <链接>' in out


def _access(method: str, path: str, status: int) -> bool:
    """按 uvicorn 访问日志的参数形状构造记录，返回是否会被写出。"""
    logger = logging.getLogger("uvicorn.access")
    record = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", method, path, "1.1", status),
        None,
    )
    return bool(logger.filter(record))


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/api/jobs", 200),
        ("GET", "/api/jobs/0f3a", 200),
        ("GET", "/api/health", 200),
        ("GET", "/static/app.js", 200),
        ("GET", "/static/style.css", 304),
        ("HEAD", "/api/jobs?x=1", 200),
    ],
)
def test_successful_polling_reads_dropped(method: str, path: str, status: int) -> None:
    setup_logging()

    assert not _access(method, path, status)


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("POST", "/api/jobs", 201),
        ("POST", "/api/jobs/0f3a/cancel", 200),
        ("POST", "/api/uploads?provider=codex", 201),
        ("GET", "/api/jobs/0f3a", 404),
        ("GET", "/api/health", 500),
        ("GET", "/api/jobs/0f3a/report", 200),
        ("GET", "/api/jobs/0f3a/report.zip", 200),
        ("GET", "/", 200),
    ],
)
def test_writes_failures_and_other_reads_kept(method: str, path: str, status: int) -> None:
    setup_logging()

    assert _access(method, path, status)


def test_main_sets_up_logging_and_locks_before_serving(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """绑定端口、恢复任务都在 serve 里：此前必须已配好日志并独占数据目录。"""
    from vidlens import __main__ as entry
    from vidlens.instance_lock import DataDirInUseError, lock_data_dir

    seen: list[int] = []

    def serve(settings: Settings) -> None:
        seen.append(len(logging.getLogger("vidlens").handlers))
        with pytest.raises(DataDirInUseError), lock_data_dir(settings.data_dir):
            pass

    monkeypatch.setenv("VIDLENS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(entry, "serve", serve)

    entry.main(["--port", "1"])

    assert seen == [1]


def test_only_first_line_of_message_written(capsys: pytest.CaptureFixture[str]) -> None:
    """外部命令的多行 stderr 可能带视频元数据"""
    setup_logging()

    logging.getLogger("vidlens.media.keyframes").warning(
        "场景检测失败：%s", "退出码 1\n    title : 秘密标题"
    )

    err = capsys.readouterr().err
    assert err.endswith("场景检测失败：退出码 1\n")
    assert "秘密标题" not in err


def _raise_chain() -> None:
    title = "秘密" + "标题"
    try:
        try:
            raise KeyError(f"转写里的{title}")
        except KeyError as cause:
            raise ValueError(f"input_value={title}") from cause
    except ValueError:
        raise RuntimeError(f"{title} https://youtu.be/abc") from None


def _raise_with_cause() -> None:
    title = "秘密" + "标题"
    try:
        raise KeyError(f"转写里的{title}")
    except KeyError as cause:
        raise ValueError(f"input_value={title}") from cause


def _raise_while_handling() -> None:
    title = "秘密" + "标题"
    try:
        raise KeyError(title)
    except KeyError:
        raise OSError(title)  # noqa: B904 — 测试隐式 context


@pytest.mark.parametrize(
    ("raiser", "names"),
    [
        (_raise_with_cause, ["ValueError", "KeyError"]),
        (_raise_while_handling, ["OSError", "KeyError"]),
        (_raise_chain, ["RuntimeError"]),
    ],
)
def test_logger_exception_writes_stack_and_types_without_text(
    capsys: pytest.CaptureFixture[str], raiser: Callable[[], None], names: list[str]
) -> None:
    """manager.py 的 logger.exception 形式"""
    setup_logging()

    try:
        raiser()
    except Exception:
        logging.getLogger("vidlens.jobs.manager").exception("工作线程意外异常（job_id=%s）", "j1")

    err = capsys.readouterr().err
    assert "ERROR vidlens.jobs.manager 工作线程意外异常（job_id=j1）\n" in err
    assert f"in {raiser.__name__}" in err
    assert [line for line in err.splitlines() if line.endswith("Error")] == names
    assert "秘密标题" not in err
    assert "youtu.be" not in err


@pytest.mark.parametrize("other_first", [True, False])
def test_exc_info_warning_omits_text_and_leaves_record_alone(
    capsys: pytest.CaptureFixture[str], other_first: bool
) -> None:
    """chinese.py 的 exc_info=True 形式；与其他处理器互不影响，先后都一样"""
    logger = logging.getLogger("vidlens")
    other = logging.StreamHandler(io.StringIO())
    if other_first:
        logger.addHandler(other)
    setup_logging()
    if not other_first:
        logger.addHandler(other)
    title = "秘密" + "标题"

    try:
        raise RuntimeError(f"{title}")
    except RuntimeError:
        logging.getLogger("vidlens.media.chinese").warning(
            "简繁转换失败，保留原文\n%s", "第二行", exc_info=True
        )

    err = capsys.readouterr().err
    assert "简繁转换失败，保留原文" in err
    assert "RuntimeError" in err
    assert title not in err
    assert "第二行" not in err
    # 记录本身不被改写，其他处理器照旧拿到完整内容
    assert f"RuntimeError: {title}" in other.stream.getvalue()
    assert "第二行" in other.stream.getvalue()


def test_uvicorn_errors_are_redacted_and_access_lines_have_time(
    capfd: pytest.CaptureFixture[str],
) -> None:
    """接口未处理异常由 uvicorn 自己写出：异常文本（可能带标题）不进日志。"""
    import uvicorn

    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    saved = [(x, x.handlers[:], x.level, x.propagate) for x in map(logging.getLogger, names)]
    title = "秘密" + "标题"
    try:
        setup_logging()
        uvicorn.Config(lambda: None, log_level="info")  # 构造时按默认配置重配日志
        try:
            raise ValueError(f"input_value={title}")
        except ValueError:
            logging.getLogger("uvicorn.error").error(
                "Exception in ASGI application\n", exc_info=True
            )
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "POST", "/api/jobs", "1.1", 201
        )
    finally:
        for logger, handlers, level, propagate in saved:
            logger.handlers = handlers
            logger.setLevel(level)
            logger.propagate = propagate

    captured = capfd.readouterr()
    assert title not in captured.err
    assert re.search(r"^\d{4}-.* ERROR uvicorn\.error Exception in ASGI", captured.err, re.M)
    assert captured.err.rstrip().endswith("ValueError")
    assert re.search(r"^\d{4}-\S+ \S+ INFO:.*POST /api/jobs", captured.out, re.M)


def test_broken_huggingface_hub_does_not_stop_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "huggingface_hub.utils.logging", None)

    setup_logging()

    assert logging.getLogger("vidlens").handlers
