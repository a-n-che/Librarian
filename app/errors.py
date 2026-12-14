import time
from collections.abc import Callable
from contextvars import ContextVar


CORE_TIMEOUT = 30
request_deadline: ContextVar[float | None] = ContextVar("request_deadline", default=None)
request_started: ContextVar[float | None] = ContextVar("request_started", default=None)
model_wait_extension: ContextVar[Callable[[float], float] | None] = ContextVar("model_wait_extension", default=None)


def allow_model_wait(seconds):
    """Extend the current HTTP request only when it performs configured LLM work."""
    extend = model_wait_extension.get()
    if extend is not None and seconds > CORE_TIMEOUT:
        check_deadline()
        request_deadline.set(extend(seconds))


class AppError(Exception):
    """An API error with an intentionally public message."""

    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = self.status_code = status
        self.code = code
        self.message = message
        self.details = details

    def payload(self):
        return {"code": self.code, "message": self.message, "details": self.details}


def timeout_error():
    started, deadline = request_started.get(), request_deadline.get()
    seconds = CORE_TIMEOUT if started is None or deadline is None else round(deadline - started, 2)
    return AppError(500, "CORE_TIMEOUT", "Превышено время выполнения операции.", {"timeout_s": seconds})


def check_deadline():
    deadline = request_deadline.get()
    if deadline is not None and time.monotonic() >= deadline:
        raise timeout_error()
