"""Builds the platform API application.

Run it with:  uvicorn --factory platform_api.main:create_app
(or `make run`, which also starts the mock upstream systems).

`create_app` takes its collaborators as arguments so tests can supply a fixed
clock and in-process transports; called with no arguments it reads the
environment and uses real sockets.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from platform_api.clock import Clock, SystemClock
from platform_api.config import REPO_ROOT, Settings, get_settings
from platform_api.dependencies import validation_errors
from platform_api.errors import ProblemError, problem_response, validation_problem
from platform_api.logging_config import configure_logging, log_event
from platform_api.middleware import RequestContextMiddleware
from platform_api.resilience import UpstreamError
from platform_api.routes import cases, customers
from platform_api.services import build_services

logger = logging.getLogger(__name__)

SPEC_PATH = REPO_ROOT / "openapi.yaml"
DEFAULT_RETRY_AFTER_SECONDS = 5

UPSTREAM_LABELS = {
    "case_system": "case system",
    "entitlement_system": "entitlement system",
    "usage_warehouse": "usage warehouse",
}


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
    webhook_transport: httpx.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> FastAPI:
    # Reading settings here means a missing secret stops start-up, not the first request.
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    services = build_services(
        settings,
        clock or SystemClock(),
        upstream_transport=upstream_transport,
        webhook_transport=webhook_transport,
        sleep=sleep,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        dispatcher_task = None
        if settings.webhook_dispatcher_enabled:
            dispatcher_task = asyncio.create_task(
                services.dispatcher.run_forever(settings.webhook_dispatch_interval_seconds)
            )
        try:
            yield
        finally:
            if dispatcher_task:
                dispatcher_task.cancel()
                with suppress(asyncio.CancelledError):
                    await dispatcher_task
            await services.aclose()

    # The contract is the hand-written openapi.yaml, so FastAPI's generated
    # schema and its docs pages are switched off and the real file is served.
    app = FastAPI(
        title="Customer Entitlement & Support Case API",
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    app.state.services = services
    app.add_middleware(RequestContextMiddleware, services=services)
    app.include_router(customers.router)
    app.include_router(cases.router)
    _add_exception_handlers(app)
    _add_utility_routes(app)
    return app


def _add_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ProblemError)
    async def handle_problem(request: Request, error: ProblemError) -> JSONResponse:
        return _respond(request, error)

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, error: RequestValidationError) -> JSONResponse:
        return _respond(request, validation_problem(validation_errors(error.errors())))

    @app.exception_handler(StarletteHTTPException)
    async def handle_http(request: Request, error: StarletteHTTPException) -> JSONResponse:
        # Raised by the framework itself, e.g. for an unknown path or wrong method.
        if error.status_code == 404:
            problem = ProblemError("not-found", "There is no resource at this path.")
        elif error.status_code == 405:
            problem = ProblemError(
                "method-not-allowed",
                "This method is not supported for this resource.",
                headers=dict(error.headers or {}),
            )
        elif error.status_code < 500:
            problem = ProblemError("validation-error", "The request could not be processed.")
        else:
            problem = ProblemError("internal-error", "An unexpected error occurred.")
        return _respond(request, problem)

    @app.exception_handler(UpstreamError)
    async def handle_upstream(request: Request, error: UpstreamError) -> JSONResponse:
        # The internal reason is logged; the client learns only which system failed and how.
        log_event(
            logger, "upstream_failure", level=logging.ERROR,
            system=error.system, kind=error.kind, reason=error.reason,
        )
        label = UPSTREAM_LABELS.get(error.system, "upstream system")
        if error.kind == "timeout":
            problem = ProblemError(
                "upstream-timeout", f"The {label} did not respond in time.", upstream=error.system
            )
        elif error.kind == "bad_response":
            problem = ProblemError(
                "upstream-error",
                f"The {label} returned a response that could not be processed.",
                upstream=error.system,
            )
        else:
            retry_after = error.retry_after_seconds or DEFAULT_RETRY_AFTER_SECONDS
            problem = ProblemError(
                "upstream-unavailable",
                f"The {label} is unavailable. Try again later.",
                headers={"Retry-After": str(retry_after)},
                upstream=error.system,
                retry_after_seconds=retry_after,
            )
        return _respond(request, problem)


def _respond(request: Request, problem: ProblemError) -> JSONResponse:
    # The middleware copies the problem type into the access log and the audit row.
    request.state.problem = problem.slug
    return problem_response(problem, request.url.path)


def _add_utility_routes(app: FastAPI) -> None:
    @app.get("/healthz", name="healthz")
    def healthz() -> dict[str, str]:
        """Liveness only: says the process is serving, not that the upstreams are up."""
        return {"status": "ok"}

    @app.get("/openapi.yaml", name="openapi_spec")
    def openapi_spec() -> FileResponse:
        return FileResponse(SPEC_PATH, media_type="application/yaml")

    @app.get("/docs", name="docs")
    def docs() -> HTMLResponse:
        # The page loads Swagger UI's script and stylesheet from a public CDN.
        return get_swagger_ui_html(openapi_url="/openapi.yaml", title="Customer Entitlement & Support Case API")
