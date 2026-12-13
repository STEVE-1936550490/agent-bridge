"""Only fixed, client-safe messages belong in these errors."""

from typing import Any


class GatewayError(Exception):
    def __init__(
        self, message: str, status: int = 400, kind: str = "invalid_request_error"
    ) -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind

    def payload(self, request_id: str) -> dict[str, Any]:
        return {
            "type": "error",
            "error": {"type": self.kind, "message": str(self)},
            "request_id": request_id,
        }
