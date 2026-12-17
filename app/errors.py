from __future__ import annotations


class AppError(Exception):
    """An application error with a stable machine-readable code.

    ``message`` is intended to be shown to the Bookify user (or logged) but must
    never contain secrets. HTTP status is only relevant when an error is raised
    while handling an API request.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int = 500,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}

    def __repr__(self) -> str:
        return f"AppError(code={self.code!r}, message={self.message!r})"
