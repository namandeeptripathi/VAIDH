"""VAIDH FastAPI application entrypoint."""

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import ai, auth, branching, documents, editor, health, matters
from app.config import get_settings
from app.realtime import ws as realtime_ws


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="VAIDH API",
        version="0.7.0",
        description="Legal document collaboration workspace backend (Milestones 1–6, Milestone 7 QA).",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Accept"],
    )

    def _is_ai_path(request) -> bool:
        path = getattr(getattr(request, "url", None), "path", "") or ""
        return "/ai/" in path or path.endswith("/ai")

    def _error_headers(request) -> dict[str, str] | None:
        return {"Cache-Control": "no-store"} if _is_ai_path(request) else None

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request, exc: HTTPException) -> JSONResponse:
        headers = _error_headers(request)
        if isinstance(exc.detail, dict):
            error_body = {
                "code": str(exc.detail.get("code", f"http_{exc.status_code}")),
                "message": str(exc.detail.get("message", "Request failed.")),
            }
            for key, value in exc.detail.items():
                if key not in {"code", "message"}:
                    error_body[key] = value
            return JSONResponse(
                status_code=exc.status_code,
                content={"error": error_body},
                headers=headers,
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"http_{exc.status_code}",
                    "message": str(exc.detail),
                }
            },
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Invalid request payload.",
                }
            },
            headers=_error_headers(request),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request, _exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "Internal server error.",
                }
            },
            headers=_error_headers(request),
        )

    app.include_router(health.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(matters.router, prefix="/api/v1")
    app.include_router(documents.router, prefix="/api/v1")
    app.include_router(editor.router, prefix="/api/v1")
    app.include_router(branching.router, prefix="/api/v1")
    app.include_router(ai.router, prefix="/api/v1")
    app.include_router(realtime_ws.router, prefix="/api/v1")
    return app


app = create_app()
