from __future__ import annotations

import logging
import re

STATUS = {
    "AUTH_REQUIRED": 401,
    "AUTH_EXPIRED": 401,
    "RATE_LIMITED": 429,
    "UPSTREAM_CHANGED": 502,
    "UPSTREAM_ERROR": 502,
    "NOT_FOUND": 404,
    "BAD_REQUEST": 400,
    "LOGIN_NOT_CONFIGURED": 400,
}


class ApiError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message

    @property
    def status(self) -> int:
        return STATUS.get(self.code, 500)

    def as_dict(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


_SECRET_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.I),
    re.compile(r"((?:access|refresh)_token['\"]?\s*[:=]\s*['\"]?)[^'\",\s}]+", re.I),
    re.compile(r"((?:SAPISID|__Secure-[0-9A-Z]+PSID\w*|SID|HSID|SSID|APISID|cookie)['\"]?\s*[:=]\s*['\"]?)[^;'\",\s}]+", re.I),
]


def redact(text: str) -> str:
    for p in _SECRET_PATTERNS:
        text = p.sub(r"\1[REDACTED]", text)
    return text


class RedactFilter(logging.Filter):
    """Last line of defence: scrub tokens/cookies from every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def setup_logging(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
