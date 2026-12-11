"""The `ai-print-knowledge-server` command."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import get_settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-print-knowledge-server", description="AI Print Knowledge Server: printed documents, searchable.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_worker = sub.add_parser("worker", help="take in print jobs and process them")
    p_worker.add_argument("--once", action="store_true", help="stop when nothing is waiting")

    p_submit = sub.add_parser("submit", help="add a file as if it had been printed")
    p_submit.add_argument("file")
    p_submit.add_argument("--name", help="job name (default: the file name)")
    p_submit.add_argument("--user", default="", help="who printed it")
    p_submit.add_argument("--type", dest="content_type", help="content type (default: detected)")

    p_serve = sub.add_parser("serve", help="run the web portal, the REST API and the MCP endpoint for AI assistants")
    p_serve.add_argument("--host", default="0.0.0.0", help="address to listen on")
    p_serve.add_argument("--port", type=int, default=8630)
    p_serve.add_argument("--mcp-port", type=int, default=8632,
                         help="port of the MCP endpoint (/mcp); 0 turns it off. It has no password: "
                              "publish this port on 127.0.0.1 only")

    sub.add_parser("reembed", help="forget every search vector and embed everything again "
                                   "(after changing EMBED_MODEL or EMBED_DIM)")

    p_reindex = sub.add_parser("reindex", help="build the index again from the job folders, for example after "
                                               "the index was lost (stop the worker first)")
    p_reindex.add_argument("--force", action="store_true", help="do it even if the worker seems to be running")

    sub.add_parser("backup", help="copy the index to backups/index-YYYYMMDD.sqlite now; the newest 14 are kept "
                                  "(the worker does this every night at 03:30)")

    p_status = sub.add_parser("status", help="what is waiting, what failed, and whether the models answer")
    p_status.add_argument("--json", action="store_true", help="print the same as JSON")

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

    if args.command == "reindex":
        from . import ops

        try:
            done = ops.reindex(s, force=args.force)
        except ops.WorkerRunning as exc:
            print(exc, file=sys.stderr)
            return 1
        left_out = f" {done['skipped']} job folder(s) could not be read and were left out." if done["skipped"] else ""
        print(f"Index rebuilt: {_count(done['jobs'], 'print')}, {_count(done['chunks'], 'passage')}, "
              f"{_count(done['assets'], 'picture and file')}, {_count(done['exports'], 'export')}.{left_out} "
              "Search by words works now; search by meaning returns as the worker embeds the text again.")
        return 0

    if args.command == "backup":
        from . import ops

        try:
            print(f"Backed up the index to {ops.backup(s)}")
        except OSError as exc:
            print(f"The backup failed: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.command == "status":
        import json

        from . import db, library

        conn = db.connect(s.db_path)
        try:
            db.migrate(conn, embed_dim=s.embed_dim)
            status = library.status(conn, s)
        finally:
            conn.close()
        print(json.dumps(status, indent=2) if args.json else _status_text(status))
        return 0

    return 2


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _status_text(status: dict) -> str:
    from .library import ago_text

    models = {True: "working", False: "not reachable", None: "not checked yet"}
    unset = "no model address is set (VLM_BASE_URL in .env)"
    if status["worker_age_s"] is None:
        seen = "not seen yet"
    else:
        running = "running" if status["worker_age_s"] < 60 else "not running"
        seen = f"{running}, last seen {ago_text(status['worker_age_s'])} ago"
    reading = f" ({status['processing']} being read now)" if status["processing"] else ""
    low = " (low: prints are accepted but wait to be read)" if status["disk_low"] else ""
    return "\n".join([
        f"Waiting:              {_count(status['queue_depth'], 'job')}{reading}",
        f"Failed:               {status['failed']}",
        f"Stored:               {_count(status['total_jobs'], 'print')}",
        f"Last print:           {status['last_job_at'] or 'none yet'}",
        f"Worker:               {seen}",
        f"Picture descriptions: {models[status['vision_ok']] if status['vision_set'] else unset}",
        f"Search by meaning:    {models[status['embeddings_ok']] if status['embeddings_set'] else unset}",
        f"Free disk space:      {status['disk_free_gb']} GB{low}",
    ])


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
