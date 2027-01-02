"""The one error shape of the HTTP API."""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """A request the server answers with an error status.

    Rendered as ``{"ok": false, "error": <message>, "code": <code>}``. ``code``
    is stable and machine-readable; the message is for a person and may change.
    """

    def __init__(self, status: int, code: str, message: str, *, retry_after: int = 0) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after

    def payload(self) -> dict[str, Any]:
        return {"ok": False, "error": self.message, "code": self.code}
