"""Builds the application."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from invarpay import __version__
from invarpay.api.guard import Limiter, address
from invarpay.api.routes import router
from invarpay.config import Settings, load
from invarpay.errors import InvarPayError
from invarpay.office import Office

logger = logging.getLogger("invarpay")
MAX_BODY = 10_000_000


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load()
    settings.check()
    office = Office(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        office.create_tables()
        if settings.demo:
            from invarpay.demo import seed

            seed(office)
        yield
        office.close()

    app = FastAPI(
        title="InvarPay",
        version=__version__,
        summary="Finds out where the money is when a payment goes wrong, and proves it.",
        lifespan=lifespan,
    )
    app.state.office = office
    app.state.limiter = Limiter()

    @app.middleware("http")
    async def protect(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        length = request.headers.get("content-length", "0")
        if not length.isdigit() or int(length) > MAX_BODY:
            return _problem(413, "The request is too large")
        if "chunked" in request.headers.get("transfer-encoding", "").lower():
            return _problem(411, "Send a Content-Length")
        if request.url.path.startswith("/v1/") and request.method != "OPTIONS":
            wait = app.state.limiter.hit(f"all:{address(request)}", settings.requests_per_minute)
            if wait:
                answer = _problem(429, f"Too many requests. Wait {int(wait)} seconds")
                answer.headers["Retry-After"] = str(int(wait))
                return answer
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/v1/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-API-Key"],
        )

    @app.exception_handler(InvarPayError)
    async def known(_: Request, error: InvarPayError) -> JSONResponse:
        return _problem(error.status, str(error))

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"][1:]) or "body"
        return _problem(422, f"{where}: {first['msg']}")

    @app.exception_handler(Exception)
    async def unknown(request: Request, error: Exception) -> JSONResponse:
        logger.exception("Error in %s %s", request.method, request.url.path)
        return _problem(500, "Something went wrong here. It is in the log of the server")

    @app.get("/health", tags=["health"])
    def alive() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/health/ready", tags=["health"], response_model=None)
    def ready() -> dict[str, Any] | JSONResponse:
        try:
            with office.db.read() as session:
                session.execute(text("SELECT 1"))
        except Exception:
            logger.exception("The database does not answer")
            return _problem(503, "The database does not answer")
        return {"status": "ready", "database": office.db.engine.dialect.name}

    app.include_router(router)
    if settings.console_dir:
        app.mount("/", StaticFiles(directory=settings.console_dir, html=True))
    return app


def _problem(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)
