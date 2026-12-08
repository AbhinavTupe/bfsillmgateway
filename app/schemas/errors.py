"""OpenAI-compatible error schemas and authentication exceptions."""

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    message: str
    type: str
    code: str | None
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class AuthenticationError(Exception):
    def __init__(self, *, error_type: str, message: str, code: str) -> None:
        self.error_type = error_type
        self.message = message
        self.code = code


def error_response(
    *, message: str, error_type: str, code: str, request_id: str
) -> ErrorResponse:
    return ErrorResponse(
        error=ErrorDetail(
            message=message,
            type=error_type,
            code=code,
            request_id=request_id,
        )
    )
