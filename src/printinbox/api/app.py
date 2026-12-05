"""The portal application."""
from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .. import db
from ..config import Settings
from ..embed import EmbedClient
from . import routes_exports, routes_files, routes_jobs, routes_ui
from .deps import require_view

_HERE = Path(__file__).parent


def create_app(s: Settings, embed_client: EmbedClient | None = None) -> FastAPI:
    conn = db.connect(s.db_path)
    try:
        db.migrate(conn, embed_dim=s.embed_dim)
    finally:
        conn.close()

    app = FastAPI(title="Print Inbox", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = s
    app.state.embed = embed_client or EmbedClient(s)     # search asks it for the query's vector

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok"

    viewers = [Depends(require_view)]
    app.include_router(routes_jobs.router, prefix="/api/v1", dependencies=viewers)
    app.include_router(routes_exports.router, prefix="/api/v1", dependencies=viewers)
    app.include_router(routes_files.router, prefix="/files", dependencies=viewers)
    app.include_router(routes_ui.router, dependencies=viewers)
    app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")
    return app
