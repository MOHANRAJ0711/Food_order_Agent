"""Domain errors raised by services. Each carries a machine-readable code so both
the REST layer and the LLM tool layer can react appropriately."""
from __future__ import annotations

from typing import Any


class ServiceError(Exception):
    status_code = 400

    def __init__(self, message: str, code: str = "bad_request", **details: Any):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": self.code, "message": self.message, **self.details}


class NotFoundError(ServiceError):
    status_code = 404

    def __init__(self, message: str, code: str = "not_found", **details: Any):
        super().__init__(message, code, **details)


class ValidationError(ServiceError):
    status_code = 422

    def __init__(self, message: str, code: str = "validation_error", **details: Any):
        super().__init__(message, code, **details)


class ConflictError(ServiceError):
    status_code = 409

    def __init__(self, message: str, code: str = "conflict", **details: Any):
        super().__init__(message, code, **details)
