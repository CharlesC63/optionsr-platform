"""FastAPI app entrypoint."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from cockpit import __version__
from cockpit.config import get_settings
from cockpit.routers import admin, health, hypothesis, orders, overview, positions, research, sleeves


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="OptionsR Cockpit", version=__version__)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_allowed_origins.split(",") if o.strip()],
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    app.include_router(overview.router)
    app.include_router(positions.router)
    app.include_router(orders.router)
    app.include_router(sleeves.router)
    app.include_router(hypothesis.router)
    app.include_router(health.router)
    app.include_router(research.router)
    app.include_router(admin.router)

    @app.get("/api/config")
    def cockpit_config() -> dict[str, object]:
        return {
            "version": __version__,
            "feature_flag_writes": settings.feature_flag_writes,
            "cognito_user_pool_id": settings.cognito_user_pool_id,
            "cognito_app_client_id": settings.cognito_app_client_id,
            "cognito_region": settings.cognito_region,
        }

    static_dir = Path(__file__).parent.parent / "static"
    if static_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")

    return app


app = create_app()
