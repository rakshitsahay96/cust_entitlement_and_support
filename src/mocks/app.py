"""The mock upstream systems, served from one process under separate path prefixes."""

from pathlib import Path

from fastapi import Depends, FastAPI

from mocks import case_system, entitlement_system, faults, usage_warehouse, webhook_receiver
from mocks.fixtures import DEFAULT_FIXTURES_DIR, load_fixtures
from mocks.state import MockState
from platform_api.clock import Clock, SystemClock


def create_mock_app(
    *,
    webhook_secret: str,
    clock: Clock | None = None,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
) -> FastAPI:
    clock = clock or SystemClock()
    app = FastAPI(title="Mock upstream systems", docs_url=None, redoc_url=None)
    app.state.mock = MockState(
        clock=clock,
        fixtures=load_fixtures(clock.now(), fixtures_dir),
        webhook_secret=webhook_secret,
    )

    for prefix, module in (
        ("case-system", case_system),
        ("entitlement-system", entitlement_system),
        ("usage-warehouse", usage_warehouse),
        ("webhook-receiver", webhook_receiver),
    ):
        app.include_router(
            module.router,
            prefix=f"/{prefix}",
            dependencies=[Depends(faults.fault_gate(prefix))],
        )
    app.include_router(faults.router)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
