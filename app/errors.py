"""One error shape for the whole API: {"error": "<machine_code>", "detail": "<human text>"}.

The agent (Milestone 3+) branches on `error` and feeds `detail` back to the planner,
so codes must be stable and details must say *what* clashed and *why*.
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class ApiError(Exception):
    status_code: int = 422

    def __init__(self, error: str, detail: str, status_code: int | None = None) -> None:
        super().__init__(detail)
        self.error = error
        self.detail = detail
        if status_code is not None:
            self.status_code = status_code


class RuleViolation(ApiError):
    """A business rule was broken (422)."""

    status_code = 422


class Conflict(ApiError):
    """The request is valid but the current state forbids it (409)."""

    status_code = 409


class NotFound(ApiError):
    status_code = 404

    def __init__(self, entity: str, entity_id: object) -> None:
        super().__init__("not_found", f"{entity} {entity_id} not found")


def _format_validation_errors(exc: RequestValidationError) -> tuple[str, list[dict]]:
    fields = []
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"] if p != "body")
        fields.append({"field": loc, "message": err["msg"]})
        parts.append(f"{loc}: {err['msg']}")
    return "; ".join(parts), fields


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code, content={"error": exc.error, "detail": exc.detail}
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        detail, fields = _format_validation_errors(exc)
        return JSONResponse(
            status_code=422,
            content={"error": "validation_error", "detail": detail, "fields": fields},
        )
