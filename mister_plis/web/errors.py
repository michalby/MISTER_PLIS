"""One error contract for the API: every problem is answered ``{"error": "<a sentence in the reader's language>"}``.

A route may raise :class:`ToolError` (→ 422) or :class:`HTTPException` (→ its status); FastAPI's own validation errors
(422) keep their list of problems under ``detail`` too, for code that reads it, and get an ``error`` sentence. Pages
(not /api/) keep FastAPI's answers.
"""

from __future__ import annotations

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..errors import ToolError
from ..i18n import tr


def install(app) -> None:
    @app.exception_handler(ToolError)
    async def tool_error(request: Request, exc: ToolError):
        return JSONResponse({"error": tr(str(exc))}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        detail = exc.detail
        if isinstance(detail, dict):  # a route that answers more than a sentence
            body = {**detail, "error": detail.get("error") or detail.get("detail") or ""}
        else:
            body = {"error": str(detail or ""), "detail": detail}
        return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        problems = exc.errors()
        first = problems[0] if problems else {}
        where = " → ".join(str(x) for x in (first.get("loc") or ())[1:])
        sentence = tr("This request isn't what the server expects: {what}",
                      what=f"{where}: {first.get('msg', '')}" if where else str(first.get("msg", "")))
        return JSONResponse({"error": sentence, "detail": [{k: v for k, v in p.items() if k in ("loc", "msg", "type")}
                                                           for p in problems]}, status_code=422)
