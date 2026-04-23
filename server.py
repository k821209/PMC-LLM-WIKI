"""
harness-PMC main server (websockets 16.0)
- HTTP: static file serving (public/)
- WS /ws/terminal: PTY bridge to Claude Code
- WS /ws/render: broadcast MCP render events to browser
- WS /api/render: receive from mcp_server.py (WebSocket)
- GET /api/papers: return paper list from SQLite
"""

import asyncio
import fcntl
import json
import mimetypes
import os
import pty
import signal
import sqlite3
import struct
import subprocess
import termios
from http import HTTPStatus
from pathlib import Path

from websockets.asyncio.server import serve, ServerConnection
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

BASE_DIR = Path(__file__).parent
PUBLIC_DIR = BASE_DIR / "public"
DB_PATH = BASE_DIR / "data" / "papers.db"
CLAUDE_BIN = Path.home() / ".local" / "bin" / "claude"

render_clients: set[ServerConnection] = set()


# ── SQLite helpers ────────────────────────────────────────────────────────────

def get_wiki_index():
    """Return wiki pages for the history sidebar."""
    if not DB_PATH.exists():
        return []
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT page_type, entity_id, title, version, updated_at "
            "FROM wiki_pages ORDER BY updated_at DESC LIMIT 100"
        ).fetchall()
        return [dict(r) for r in rows]


def get_wiki_page(page_type: str, entity_id: str):
    """Return a single wiki page with its entity links."""
    if not DB_PATH.exists():
        return None
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        page = conn.execute(
            "SELECT * FROM wiki_pages WHERE page_type=? AND entity_id=?",
            (page_type, entity_id),
        ).fetchone()
        if not page:
            return None
        page = dict(page)
        links = conn.execute(
            "SELECT from_type, from_id, to_type, to_id, link_type, context "
            "FROM entity_links "
            "WHERE (from_type=? AND from_id=?) OR (to_type=? AND to_id=?) "
            "ORDER BY created_at DESC",
            (page_type, entity_id, page_type, entity_id),
        ).fetchall()
        page["links"] = [dict(r) for r in links]
        page["meta"] = {}
        return page


def make_response(status: HTTPStatus, content_type: str, body: bytes) -> Response:
    headers = Headers(
        [("Content-Type", content_type), ("Content-Length", str(len(body)))]
    )
    return Response(status.value, status.phrase, headers, body)


# ── HTTP process_request (handles non-WS paths) ───────────────────────────────

def process_request(connection: ServerConnection, request: Request) -> Response | None:
    path = request.path

    # WebSocket paths: let through
    if path in ("/ws/terminal", "/ws/render", "/api/render"):
        return None

    # GET /api/page?type=paper&id=PMC123
    if path.startswith("/api/page"):
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(path).query)
        ptype = qs.get("type", [""])[0]
        pid   = qs.get("id",   [""])[0]
        page  = get_wiki_page(ptype, pid) if ptype and pid else None
        body  = json.dumps(page or {}).encode()
        headers = Headers([
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
            ("Access-Control-Allow-Origin", "*"),
        ])
        status = HTTPStatus.OK if page else HTTPStatus.NOT_FOUND
        return Response(status.value, status.phrase, headers, body)

    # GET /api/papers  (now returns wiki index)
    if path == "/api/papers":
        papers = get_wiki_index()
        body = json.dumps(papers).encode()
        headers = Headers([
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
            ("Access-Control-Allow-Origin", "*"),
        ])
        return Response(HTTPStatus.OK.value, HTTPStatus.OK.phrase, headers, body)

    # Static files
    file_path = PUBLIC_DIR / (path.lstrip("/") or "index.html")
    if file_path.exists() and file_path.is_file():
        mime, _ = mimetypes.guess_type(str(file_path))
        mime = mime or "application/octet-stream"
        body = file_path.read_bytes()
        headers = Headers([
            ("Content-Type", mime),
            ("Content-Length", str(len(body))),
        ])
        return Response(HTTPStatus.OK.value, HTTPStatus.OK.phrase, headers, body)

    return make_response(HTTPStatus.NOT_FOUND, "text/plain", b"Not Found")


# ── WebSocket: terminal (PTY bridge) ─────────────────────────────────────────

async def terminal_handler(websocket: ServerConnection):
    master_fd, slave_fd = pty.openpty()
    env = {**os.environ, "TERM": "xterm-256color"}
    proc = subprocess.Popen(
        [str(CLAUDE_BIN)],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
        env=env,
    )
    os.close(slave_fd)
    loop = asyncio.get_event_loop()

    def on_pty_output():
        try:
            data = os.read(master_fd, 4096)
            asyncio.ensure_future(websocket.send(data))
        except OSError:
            pass

    loop.add_reader(master_fd, on_pty_output)
    try:
        async for raw in websocket:
            try:
                msg = json.loads(raw) if isinstance(raw, str) else {}
            except json.JSONDecodeError:
                continue
            if msg.get("type") == "input":
                os.write(master_fd, msg["data"].encode())
            elif msg.get("type") == "resize":
                cols = int(msg.get("cols", 80))
                rows = int(msg.get("rows", 24))
                winsize = struct.pack("HHHH", rows, cols, 0, 0)
                fcntl.ioctl(master_fd, termios.TIOCSWINSZ, winsize)
    except Exception:
        pass
    finally:
        loop.remove_reader(master_fd)
        try:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
        try:
            os.close(master_fd)
        except OSError:
            pass


# ── WebSocket: render broadcast ───────────────────────────────────────────────

async def render_handler(websocket: ServerConnection):
    render_clients.add(websocket)
    try:
        await websocket.wait_closed()
    finally:
        render_clients.discard(websocket)


# ── WebSocket: /api/render (receive from mcp_server.py) ──────────────────────

async def api_render_handler(websocket: ServerConnection):
    try:
        async for raw in websocket:
            if not render_clients:
                continue
            msg = json.loads(raw)
            await asyncio.gather(
                *[c.send(raw) for c in list(render_clients)],
                return_exceptions=True,
            )
            # Auto-refresh history sidebar when wiki pages change
            if msg.get("type") in ("render_wiki_page",):
                papers = get_wiki_index()
                history_msg = json.dumps({"type": "history_update", "data": papers})
                await asyncio.gather(
                    *[c.send(history_msg) for c in list(render_clients)],
                    return_exceptions=True,
                )
    except Exception:
        pass


# ── Main router ───────────────────────────────────────────────────────────────

async def ws_router(websocket: ServerConnection):
    path = websocket.request.path
    if path == "/ws/terminal":
        await terminal_handler(websocket)
    elif path == "/ws/render":
        await render_handler(websocket)
    elif path == "/api/render":
        await api_render_handler(websocket)
    else:
        await websocket.close(1008, "Unknown path")


# ── Entry point ───────────────────────────────────────────────────────────────

async def main():
    print("harness-PMC → http://localhost:8000")
    async with serve(
        ws_router,
        "localhost",
        8000,
        process_request=process_request,
    ):
        await asyncio.get_running_loop().create_future()


if __name__ == "__main__":
    asyncio.run(main())
