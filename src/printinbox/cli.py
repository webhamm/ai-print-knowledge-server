"""The `printinbox` command."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import get_settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="printinbox", description="Print Inbox: printed documents, searchable.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_worker = sub.add_parser("worker", help="take in print jobs and process them")
    p_worker.add_argument("--once", action="store_true", help="stop when nothing is waiting")

    p_submit = sub.add_parser("submit", help="add a file as if it had been printed")
    p_submit.add_argument("file")
    p_submit.add_argument("--name", help="job name (default: the file name)")
    p_submit.add_argument("--user", default="", help="who printed it")
    p_submit.add_argument("--type", dest="content_type", help="content type (default: detected)")

    p_serve = sub.add_parser("serve", help="run the web portal, the REST API and the MCP endpoint for Hermes")
    p_serve.add_argument("--host", default="0.0.0.0", help="address to listen on")
    p_serve.add_argument("--port", type=int, default=8630)
    p_serve.add_argument("--mcp-port", type=int, default=8632,
                         help="port of the MCP endpoint (/mcp); 0 turns it off. It has no password: "
                              "publish this port on 127.0.0.1 only")

    sub.add_parser("reembed", help="forget every search vector and embed everything again "
                                   "(after changing EMBED_MODEL or EMBED_DIM)")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    s = get_settings()

    if args.command == "worker":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        from . import worker

        worker.run(s, once=args.once)
        return 0

    if args.command == "submit":
        from . import inbox

        path = Path(args.file)
        if not path.is_file():
            print(f"file not found: {path}", file=sys.stderr)
            return 2
        print(inbox.submit(s, path, job_name=args.name, user_name=args.user, content_type=args.content_type))
        return 0

    if args.command == "reembed":
        from . import db, embeddings

        conn = db.connect(s.db_path)
        try:
            db.migrate(conn, embed_dim=s.embed_dim)
            waiting = embeddings.reset(conn, s)
        finally:
            conn.close()
        print(f"{waiting} chunk(s) will be embedded again with {s.embed_model} ({s.embed_dim} numbers each); "
              "the worker does it in the background, and search matches words only until it has")
        return 0

    if args.command == "serve":
        _serve(s, args.host, args.port, args.mcp_port)
        return 0

    return 2


def _serve(s, host: str, port: int, mcp_port: int) -> None:
    """The portal on `port` and, unless `mcp_port` is 0, the MCP endpoint on its
    own port, in one process. When either stops, both stop."""
    import asyncio

    import uvicorn

    from .api.app import create_app

    apps = [(create_app(s), port)]
    if mcp_port:
        from . import mcp_server

        apps.append((mcp_server.http_app(s), mcp_port))
    servers = [uvicorn.Server(uvicorn.Config(app, host=host, port=at, log_level="info")) for app, at in apps]

    async def run() -> None:
        tasks = [asyncio.create_task(server.serve()) for server in servers]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for server in servers:
            server.should_exit = True
        await asyncio.gather(*tasks)

    asyncio.run(run())


if __name__ == "__main__":
    sys.exit(main())
