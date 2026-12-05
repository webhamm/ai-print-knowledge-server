"""What every route needs: settings, a database connection, and the access rules."""
from __future__ import annotations

import hmac
import sqlite3
from typing import Iterator
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from .. import db
from ..config import Settings

_basic = HTTPBasic(auto_error=False)
_CHALLENGE = {"WWW-Authenticate": 'Basic realm="Print Inbox"'}


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_embed(request: Request):
    return request.app.state.embed


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    conn = db.connect(request.app.state.settings.db_path, check_same_thread=False)
    try:
        yield conn
    finally:
        conn.close()


def _same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode(), expected.encode())


def require_view(request: Request, credentials: HTTPBasicCredentials | None = Depends(_basic)) -> None:
    """Open on the LAN unless PORTAL_PASSWORD is set; then any user name with that password."""
    s: Settings = request.app.state.settings
    if not s.portal_password:
        return
    if credentials and (
        _same(credentials.password, s.portal_password)
        or (s.portal_admin_password and _same(credentials.password, s.portal_admin_password))
    ):
        return
    raise HTTPException(401, "A password is needed to view Print Inbox.", headers=_CHALLENGE)


def require_same_site(request: Request) -> None:
    """A form on some other website must not be able to make things happen here."""
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(403, "This must come from the portal itself.")


def require_admin(request: Request, credentials: HTTPBasicCredentials | None = Depends(_basic)) -> None:
    """Reprocess, re-caption and delete: off unless PORTAL_ADMIN_PASSWORD is set."""
    s: Settings = request.app.state.settings
    if not s.portal_admin_password:
        raise HTTPException(403, "Admin actions are turned off. Set PORTAL_ADMIN_PASSWORD to turn them on.")
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(403, "Admin actions must come from the portal itself.")
    if credentials and _same(credentials.password, s.portal_admin_password):
        return
    raise HTTPException(401, "The admin password is needed for this.", headers=_CHALLENGE)
