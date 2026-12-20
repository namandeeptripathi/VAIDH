"""VAIDH FastAPI application entrypoint."""

from contextlib import asynccontextmanager
import logging
import time

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import ai, auth, branching, documents, editor, health, matters
from app.config import get_settings, validate_production_settings
from app.observability.logging import configure_logging, request_id_var, sanitize_request_id
from app.observability.metrics import get_metrics
from app.realtime import ws as realtime_ws

_req_logger = logging.getLogger("vaidh.http")


def create_app() -> FastAPI:
    settings = get_settings()
    validate_production_settings(settings)
    configure_logging(env=settings.env, log_level=settings.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        validate_production_settings(get_settings())
        yield

    app = FastAPI(
        title="VAIDH API",
        version="0.7.0",
        description="Legal document collaboration workspace backend (Milestones 1–6, Milestone 7 QA).",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Accept", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
    )

    @app.middleware("http")
    async def observability_middleware(request, call_next):
        req_id = sanitize_request_id(request.headers.get("x-request-id"))
        token = request_id_var.set(req_id)
        metrics = get_metrics()
        metrics.inc_active()
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            duration_ms = (time.perf_counter() - started) * 1000.0
            metrics.dec_active()
            route_obj = request.scope.get("route")
            route_template = getattr(route_obj, "path", None) or "unmatched"
            metrics.observe_request(
                method=request.method,
                route=route_template,
                status_code=status_code,
                duration_ms=duration_ms,
            )
            try:
                _req_logger.info(
                    "request_completed",
                    extra={
                        "method": request.method,
                        "route": route_template,
                        "status_code": status_code,
                        "duration_ms": round(duration_ms, 2),
                    },
                )
            except Exception:
                pass
            request_id_var.reset(token)

    def _is_ai_path(request) -> bool:
        path = getattr(getattr(request, "url", None), "path", "") or ""
        return "/ai/" in path or path.endswith("/ai")

    def _error_headers(request) -> dict[str, str] | None:
        return {"Cache-Control": "no-store"} if _is_ai_path(request) else None

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request, exc: HTTPException) -> JSONResponse:
        headers = dict(_error_headers(request) or {})
        if exc.headers:
            headers.update(exc.headers)
        response_headers = headers or None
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
                headers=response_headers,
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"http_{exc.status_code}",
                    "message": str(exc.detail),
                }
            },
            headers=response_headers,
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
