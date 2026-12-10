"""What every route needs: settings, a database connection, and the access rules."""
from __future__ import annotations

import hmac
import ipaddress
import sqlite3
from typing import Iterator
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from .. import db
from ..config import Settings

_basic = HTTPBasic(auto_error=False)
_CHALLENGE = {"WWW-Authenticate": 'Basic realm="AI Print Knowledge Server"'}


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


# Endings a name on a home or office network has. A name on the public internet never has one.
_LOCAL_ENDINGS = (".local", ".lan", ".home.arpa", ".internal", ".localhost", ".home", ".localdomain", ".fritz.box")


def host_allowed(host: str, s: Settings) -> bool:
    """Whether the name a browser used for the portal is one this machine goes by.

    Without this check a website can point a name of its own at this machine's
    address and read the portal through the browser of anyone who visits it.
    An address in numbers, a name with no dot, a name with a local ending and
    the host of PORTAL_BASE_URL are answered; every other name is not.
    """
    if not host:
        return True
    try:
        name = (urlsplit(f"//{host}").hostname or "").rstrip(".")
    except ValueError:
        return False
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if "." not in name or name.endswith(_LOCAL_ENDINGS):
        return True
    return name == (urlsplit(s.portal_base_url).hostname or "").lower()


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
    raise HTTPException(401, "A password is needed to view AI Print Knowledge Server.", headers=_CHALLENGE)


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
