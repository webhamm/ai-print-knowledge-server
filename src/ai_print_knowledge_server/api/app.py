"""The portal application."""
from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .. import db
from ..config import Settings
from ..embed import EmbedClient
from . import routes_edit_ui, routes_edits, routes_exports, routes_files, routes_jobs, routes_ui
from .deps import host_allowed, require_view

_HERE = Path(__file__).parent


def create_app(s: Settings, embed_client: EmbedClient | None = None) -> FastAPI:
    conn = db.connect(s.db_path)
    try:
        db.migrate(conn, embed_dim=s.embed_dim)
    finally:
        conn.close()

    app = FastAPI(title="AI Print Knowledge Server", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = s
    routes_ui.templates.env.globals["assistant_name"] = s.assistant_name
    app.state.embed = embed_client or EmbedClient(s)     # search asks it for the query's vector

    @app.middleware("http")
    async def only_this_machines_names(request: Request, call_next):
        host = request.headers.get("host", "")
        if not host_allowed(host, s):
            return PlainTextResponse(
                f"AI Print Knowledge Server does not answer to the name {host!r}. If this is the right address for it, "
                "set PORTAL_BASE_URL to that address in .env and restart.\n", status_code=421)
        return await call_next(request)

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok"

    viewers = [Depends(require_view)]
    app.include_router(routes_jobs.router, prefix="/api/v1", dependencies=viewers)
    app.include_router(routes_exports.router, prefix="/api/v1", dependencies=viewers)
    app.include_router(routes_edits.router, prefix="/api/v1", dependencies=viewers)
    app.include_router(routes_files.router, prefix="/files", dependencies=viewers)
    app.include_router(routes_ui.router, dependencies=viewers)
    app.include_router(routes_edit_ui.router, dependencies=viewers)
    app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")
    return app
