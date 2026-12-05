"""The `printinbox` command."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import get_settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="printinbox", description="Print Inbox: printed documents, searchable.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_worker = sub.add_parser("worker", help="take in print jobs and process them")
    p_worker.add_argument("--once", action="store_true", help="stop when nothing is waiting")

    p_submit = sub.add_parser("submit", help="add a file as if it had been printed")
    p_submit.add_argument("file")
    p_submit.add_argument("--name", help="job name (default: the file name)")
    p_submit.add_argument("--user", default="", help="who printed it")
    p_submit.add_argument("--type", dest="content_type", help="content type (default: detected)")

    p_serve = sub.add_parser("serve", help="run the web portal and REST API")
    p_serve.add_argument("--host", default="0.0.0.0", help="address to listen on")
    p_serve.add_argument("--port", type=int, default=8630)

    sub.add_parser("reembed", help="forget every search vector and embed everything again "
                                   "(after changing EMBED_MODEL or EMBED_DIM)")

    args = parser.parse_args(argv)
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
        import uvicorn

        from .api.app import create_app

        uvicorn.run(create_app(s), host=args.host, port=args.port, log_level="info")
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
