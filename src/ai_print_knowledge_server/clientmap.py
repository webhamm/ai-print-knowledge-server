"""Which client sent which spool file.

`ippeveprinter` does not tell the job hook who sent a job, but its `-v` log
does: a `<client> Print-Job …` (or `Send-Document`) line is followed by
`Created job file "<path>"`. This module pairs the two. When the pairing is
not certain the answer is "unknown", never a guess.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Callable, Iterable

_OP_RE = re.compile(r"^(\S+) (?:Print-Job|Send-Document)(?: (.*))?$")
_CREATED_RE = re.compile(r'^Created job file "(.+)", format ')
_REFUSED = ("client-error-", "server-error-")
_MAX_PENDING = 50
_MAX_PATHS = 500


class _Pairer:
    """Feed log lines in order; get (spool path, client or None) for each job file."""

    def __init__(self, pending: Iterable[str] = (), ambiguous: bool = False):
        self.pending: list[str] = list(pending)
        # Set when two clients were mid-submission at once. Dropping one pending
        # entry then is a guess about whose file it was, so nothing is assigned
        # until every submission from that moment has been accounted for.
        self.ambiguous = ambiguous

    def feed(self, line: str) -> tuple[str, str | None] | None:
        line = line.rstrip("\r\n")
        created = _CREATED_RE.match(line)
        if created:
            if len(set(self.pending)) > 1:
                self.ambiguous = True
            client = self.pending[0] if self.pending and not self.ambiguous else None
            if self.pending:
                self.pending.pop(0)
            if not self.pending:
                self.ambiguous = False
            return created.group(1), client
        op = _OP_RE.match(line)
        if op:
            client, rest = op.group(1), op.group(2) or ""
            if rest.startswith(_REFUSED):
                # The request was turned away (for example "busy"): no file will follow.
                if client in self.pending:
                    self.pending.remove(client)
                if not self.pending:
                    self.ambiguous = False
            elif not rest.startswith("successful-"):
                self.pending.append(client)
                del self.pending[:-_MAX_PENDING]
        return None


def parse_log(lines: Iterable[str]) -> dict[str, str | None]:
    """Spool path → client for every job file in the log (the last one wins for a reused path)."""
    pairer = _Pairer()
    found: dict[str, str | None] = {}
    for line in lines:
        hit = pairer.feed(line)
        if hit:
            found[hit[0]] = hit[1]
    return found


class ClientMap:
    """Reads the log incrementally and remembers its place between runs.

    A spool path can repeat (the printer restarts its numbering), so clients
    are queued per path and handed out oldest first, once each.
    """

    def __init__(self, log_path: Path, state_path: Path):
        self.log_path = Path(log_path)
        self.state_path = Path(state_path)
        self._offset = 0
        self._pending: list[str] = []
        self._ambiguous = False
        self._found: dict[str, list[str | None]] = {}
        self._load()

    def lookup(self, spool_path: str) -> str | None:
        self._read_new_lines()
        queue = self._found.get(spool_path)
        client = queue.pop(0) if queue else None
        if queue is not None and not queue:
            del self._found[spool_path]
        self._save()
        return client

    def _load(self) -> None:
        try:
            state = json.loads(self.state_path.read_text())
            self._offset = int(state["offset"])
            self._pending = [str(c) for c in state["pending"]]
            self._ambiguous = bool(state.get("ambiguous", False))
            self._found = {str(k): list(v) for k, v in state["found"].items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self._offset, self._pending, self._ambiguous, self._found = 0, [], False, {}

    def _save(self) -> None:
        state = {"offset": self._offset, "pending": self._pending,
                 "ambiguous": self._ambiguous, "found": self._found}
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            tmp.write_text(json.dumps(state))
            os.replace(tmp, self.state_path)
        except OSError:
            pass  # the map still works for this process; it re-reads the log next time

    def _read_new_lines(self) -> None:
        try:
            size = self.log_path.stat().st_size
        except OSError:
            return
        if size < self._offset:  # rotated or truncated
            self._offset, self._pending, self._ambiguous = 0, [], False
        if size == self._offset:
            return
        pairer = _Pairer(self._pending, self._ambiguous)
        try:
            with open(self.log_path, "rb") as fh:
                fh.seek(self._offset)
                data = fh.read(size - self._offset)
        except OSError:
            return
        end = data.rfind(b"\n") + 1  # leave a half-written line for next time
        for raw in data[:end].splitlines():
            hit = pairer.feed(raw.decode("utf-8", "replace"))
            if hit:
                self._found.setdefault(hit[0], []).append(hit[1])
        while len(self._found) > _MAX_PATHS:
            del self._found[next(iter(self._found))]
        self._offset += end
        self._pending, self._ambiguous = pairer.pending, pairer.ambiguous


def _resolve_quick(name: str, timeout: float = 1.0) -> str | None:
    """Best-effort name → IPv4 address; never waits longer than `timeout`."""
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(socket.gethostbyname, name).result(timeout=timeout)
    except (OSError, FutureTimeout):
        return None
    finally:
        pool.shutdown(wait=False)


def split_client(client: str | None, resolve: Callable[[str], str | None] = _resolve_quick) -> tuple[str, str]:
    """Turn the log's client token into (host name, IP address); either may be empty."""
    if not client:
        return "", ""
    if client == "localhost":
        return "localhost", "127.0.0.1"
    try:
        return "", str(ipaddress.ip_address(client.strip("[]")))
    except ValueError:
        return client, resolve(client) or ""
