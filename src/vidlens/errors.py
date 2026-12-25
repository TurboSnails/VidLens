"""统一错误码。所有对用户可见的失败都通过 VidLensError 携带一个 ErrorCode 和中文说明。

契约文件：只由 Orchestrator 修改，其他模块只读。
"""

from enum import StrEnum


class ErrorCode(StrEnum):
    # 输入与链接解析（F1）
    INVALID_INPUT = "INVALID_INPUT"
    UNSUPPORTED_URL = "UNSUPPORTED_URL"
    PLATFORM_NOT_SUPPORTED_YET = "PLATFORM_NOT_SUPPORTED_YET"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    PRIVATE_VIDEO = "PRIVATE_VIDEO"
    GEO_RESTRICTED = "GEO_RESTRICTED"
    VIDEO_UNAVAILABLE = "VIDEO_UNAVAILABLE"
    NO_VIDEO = "NO_VIDEO"
    DOWNLOAD_FAILED = "DOWNLOAD_FAILED"
    # 视频获取（F2）
    VIDEO_TOO_LONG = "VIDEO_TOO_LONG"
    # 转写与抽帧（F3/F4）
    TRANSCRIBE_FAILED = "TRANSCRIBE_FAILED"
    FRAMES_FAILED = "FRAMES_FAILED"
    # 分析（F5）
    LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"
    ANALYSIS_REFUSED = "ANALYSIS_REFUSED"
    ANALYSIS_INCOMPLETE = "ANALYSIS_INCOMPLETE"
    LLM_ERROR = "LLM_ERROR"
    # 本地上传
    UNSUPPORTED_FILE = "UNSUPPORTED_FILE"  # 扩展名不在白名单或不是可识别的视频
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    INSUFFICIENT_STORAGE = "INSUFFICIENT_STORAGE"
    # 文档（F6）
    RENDER_FAILED = "RENDER_FAILED"
    # 任务与 API
    INTERRUPTED = "INTERRUPTED"
    INVALID_STATE = "INVALID_STATE"
    FORBIDDEN = "FORBIDDEN"  # 跨站写请求，或远程端口上身份不符
    NOT_FOUND = "NOT_FOUND"
    INTERNAL = "INTERNAL"


class VidLensError(Exception):
    """带错误码的业务异常。message 必须是给用户看的中文说明。"""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class JobCancelled(Exception):
    """用户取消任务时由 CancelToken 抛出，流水线据此把任务置为 cancelled。"""
