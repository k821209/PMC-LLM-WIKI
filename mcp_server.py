"""
harness-PMC MCP server — LLM-WIKI edition
Operations: Ingest / Query / Lint
"""

import json
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "data" / "papers.db"
RENDER_WS_URL = "ws://localhost:8000/api/render"

# ── SQLite ────────────────────────────────────────────────────────────────────

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn):
    conn.executescript("""
        -- Raw sources (immutable — LLM reads, never writes)
        CREATE TABLE IF NOT EXISTS raw_sources (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            pmcid       TEXT,
            source_type TEXT DEFAULT 'paper',
            raw_content TEXT,
            fetched_at  DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        -- Wiki entity pages (LLM-maintained)
        CREATE TABLE IF NOT EXISTS wiki_pages (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            page_type   TEXT,
            entity_id   TEXT,
            title       TEXT,
            content     TEXT,
            version     INTEGER DEFAULT 1,
            created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at  DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_wiki ON wiki_pages(page_type, entity_id);

        -- Entity cross-references
        CREATE TABLE IF NOT EXISTS entity_links (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            from_type   TEXT,
            from_id     TEXT,
            to_type     TEXT,
            to_id       TEXT,
            link_type   TEXT,
            context     TEXT,
            created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_link
            ON entity_links(from_type, from_id, to_type, to_id, link_type);

        -- Contradiction flags (Lint output)
        CREATE TABLE IF NOT EXISTS contradictions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            paper_a     TEXT,
            paper_b     TEXT,
            topic       TEXT,
            description TEXT,
            status      TEXT DEFAULT 'open',
            created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        -- Knowledge log
        CREATE TABLE IF NOT EXISTS knowledge_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            operation   TEXT,
            entity_id   TEXT,
            summary     TEXT,
            created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.commit()


# ── MCP stdio transport ───────────────────────────────────────────────────────

def read_message():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line or line in (b"\r\n", b"\n"):
            break
        key, _, val = line.decode().partition(":")
        headers[key.strip().lower()] = val.strip()
    length = int(headers.get("content-length", 0))
    if length == 0:
        return None
    return json.loads(sys.stdin.buffer.read(length))


def write_message(msg: dict):
    body = json.dumps(msg, ensure_ascii=False).encode()
    sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    sys.stdout.buffer.flush()


# ── Render push via WebSocket ─────────────────────────────────────────────────

_ws_sock = None

def _get_ws():
    global _ws_sock
    if _ws_sock is not None:
        try:
            _ws_sock.fileno()
            return _ws_sock
        except Exception:
            _ws_sock = None

    import socket, base64, os as _os
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.connect(("localhost", 8000))
    key = base64.b64encode(_os.urandom(16)).decode()
    sock.sendall((
        "GET /api/render HTTP/1.1\r\n"
        "Host: localhost:8000\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    ).encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        resp += sock.recv(1024)
    _ws_sock = sock
    return sock


def _ws_send_text(sock, text: str):
    import os as _os
    data = text.encode()
    mask = _os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    n = len(data)
    if n < 126:
        hdr = bytes([0x81, 0x80 | n]) + mask
    elif n < 65536:
        hdr = bytes([0x81, 0xFE]) + n.to_bytes(2, "big") + mask
    else:
        hdr = bytes([0x81, 0xFF]) + n.to_bytes(8, "big") + mask
    sock.sendall(hdr + masked)


def push_render(render_type: str, data: dict):
    msg = json.dumps({"type": render_type, "data": data}, ensure_ascii=False)
    try:
        _ws_send_text(_get_ws(), msg)
    except Exception as e:
        sys.stderr.write(f"[mcp] push failed: {e}\n")


# ── Tool definitions ──────────────────────────────────────────────────────────

TOOLS = [
    # ── INGEST ──
    {
        "name": "ingest_paper",
        "description": (
            "INGEST operation. Store the raw paper content in raw_sources (immutable), "
            "then create or update the paper's wiki entity page. "
            "Call this first when starting to analyze a new PMC paper."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["pmcid", "title", "wiki_content"],
            "properties": {
                "pmcid":        {"type": "string", "description": "e.g. PMC9876543"},
                "title":        {"type": "string"},
                "authors":      {"type": "array", "items": {"type": "string"}},
                "journal":      {"type": "string"},
                "year":         {"type": "string"},
                "doi":          {"type": "string"},
                "raw_content":  {"type": "string", "description": "Full raw text of the paper (optional)"},
                "wiki_content": {
                    "type": "string",
                    "description": (
                        "Structured markdown for this paper's wiki page. "
                        "Include sections: ## Abstract, ## Key Findings, "
                        "## Methods, ## Results, ## Discussion. "
                        "Add [[ConceptName]] for concepts to cross-reference."
                    ),
                },
            },
        },
    },
    {
        "name": "update_wiki_page",
        "description": (
            "INGEST operation. Create or update a concept or author entity page in the wiki. "
            "Use this to build concept pages (e.g. 'soybean yield', 'QTL mapping') "
            "or author profile pages that integrate knowledge across papers."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["page_type", "entity_id", "title", "wiki_content"],
            "properties": {
                "page_type":    {"type": "string", "enum": ["concept", "author", "index"]},
                "entity_id":    {"type": "string", "description": "slug, e.g. 'soybean-yield', 'kim-2024'"},
                "title":        {"type": "string"},
                "wiki_content": {"type": "string", "description": "Structured markdown for this entity page"},
            },
        },
    },
    {
        "name": "link_entities",
        "description": (
            "INGEST operation. Record a cross-reference between two entities "
            "(paper↔concept, paper↔author, concept↔concept)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["from_type", "from_id", "to_type", "to_id", "link_type"],
            "properties": {
                "from_type": {"type": "string", "enum": ["paper", "concept", "author"]},
                "from_id":   {"type": "string"},
                "to_type":   {"type": "string", "enum": ["paper", "concept", "author"]},
                "to_id":     {"type": "string"},
                "link_type": {
                    "type": "string",
                    "enum": ["mentions", "discusses", "contradicts", "supports", "authored_by", "related_to"],
                },
                "context":   {"type": "string", "description": "Brief note on why this link exists"},
            },
        },
    },
    {
        "name": "flag_contradiction",
        "description": (
            "INGEST / LINT operation. Flag a contradiction between two papers on a specific topic. "
            "These appear as warning cards in the left panel."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["paper_a", "paper_b", "topic", "description"],
            "properties": {
                "paper_a":     {"type": "string", "description": "First PMCID"},
                "paper_b":     {"type": "string", "description": "Second PMCID"},
                "topic":       {"type": "string"},
                "description": {"type": "string", "description": "What exactly contradicts"},
            },
        },
    },
    # ── QUERY ──
    {
        "name": "get_wiki_page",
        "description": (
            "QUERY operation. Retrieve and render an entity page (paper, concept, author) "
            "in the left panel. Also returns its cross-references."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["page_type", "entity_id"],
            "properties": {
                "page_type": {"type": "string", "enum": ["paper", "concept", "author", "index"]},
                "entity_id": {"type": "string"},
            },
        },
    },
    {
        "name": "search_wiki",
        "description": "QUERY operation. Full-text search across all wiki entity pages.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "page_type": {
                    "type": "string",
                    "enum": ["paper", "concept", "author"],
                    "description": "Filter by entity type (optional)",
                },
            },
        },
    },
    {
        "name": "get_entity_links",
        "description": "QUERY operation. Get all cross-references for a given entity.",
        "inputSchema": {
            "type": "object",
            "required": ["entity_type", "entity_id"],
            "properties": {
                "entity_type": {"type": "string", "enum": ["paper", "concept", "author"]},
                "entity_id":   {"type": "string"},
            },
        },
    },
    {
        "name": "list_wiki_pages",
        "description": "QUERY operation. List wiki pages of a given type.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "page_type": {"type": "string", "enum": ["paper", "concept", "author", "index"]},
                "limit":     {"type": "integer", "default": 30},
            },
        },
    },
    # ── LINT ──
    {
        "name": "list_contradictions",
        "description": "LINT operation. List unresolved contradictions between papers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["open", "resolved", "all"], "default": "open"},
            },
        },
    },
    {
        "name": "resolve_contradiction",
        "description": "LINT operation. Mark a contradiction as resolved.",
        "inputSchema": {
            "type": "object",
            "required": ["contradiction_id"],
            "properties": {"contradiction_id": {"type": "integer"}},
        },
    },
    {
        "name": "get_knowledge_log",
        "description": "LINT operation. Return recent ingest/query/lint operation history.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 20}},
        },
    },
    # ── UTILITY ──
    {
        "name": "clear_panel",
        "description": "Clear the left rendering panel UI only (database is unchanged).",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


# ── Tool handlers ─────────────────────────────────────────────────────────────

def _log(conn, operation, entity_id, summary):
    conn.execute(
        "INSERT INTO knowledge_log (operation, entity_id, summary) VALUES (?, ?, ?)",
        (operation, entity_id, summary),
    )


def _get_links(conn, entity_type, entity_id):
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """SELECT from_type, from_id, to_type, to_id, link_type, context
           FROM entity_links
           WHERE (from_type=? AND from_id=?) OR (to_type=? AND to_id=?)
           ORDER BY created_at DESC""",
        (entity_type, entity_id, entity_type, entity_id),
    ).fetchall()
    return [dict(r) for r in rows]


# ── INGEST ────────────────────────────────────────────────────────────────────

def handle_ingest_paper(args, conn):
    pmcid = args["pmcid"]
    raw = args.get("raw_content", "")
    if raw:
        conn.execute(
            "INSERT INTO raw_sources (pmcid, source_type, raw_content) VALUES (?, 'paper', ?)",
            (pmcid, raw),
        )

    meta = {
        "title": args.get("title", ""),
        "authors": args.get("authors", []),
        "journal": args.get("journal", ""),
        "year": args.get("year", ""),
        "doi": args.get("doi", ""),
    }

    # Upsert wiki page
    existing = conn.execute(
        "SELECT id, version FROM wiki_pages WHERE page_type='paper' AND entity_id=?", (pmcid,)
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE wiki_pages SET title=?, content=?, version=version+1, updated_at=CURRENT_TIMESTAMP "
            "WHERE page_type='paper' AND entity_id=?",
            (meta["title"], args["wiki_content"], pmcid),
        )
        version = existing[1] + 1
    else:
        conn.execute(
            "INSERT INTO wiki_pages (page_type, entity_id, title, content) VALUES ('paper', ?, ?, ?)",
            (pmcid, meta["title"], args["wiki_content"]),
        )
        version = 1

    _log(conn, "ingest", pmcid, f"Ingested paper: {meta['title'][:80]}")
    conn.commit()

    links = _get_links(conn, "paper", pmcid)
    push_render("render_wiki_page", {
        "page_type": "paper",
        "entity_id": pmcid,
        "title": meta["title"],
        "meta": meta,
        "content": args["wiki_content"],
        "version": version,
        "links": links,
    })
    return {"success": True, "pmcid": pmcid, "version": version}


def handle_update_wiki_page(args, conn):
    page_type = args["page_type"]
    entity_id = args["entity_id"]
    existing = conn.execute(
        "SELECT id, version FROM wiki_pages WHERE page_type=? AND entity_id=?",
        (page_type, entity_id),
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE wiki_pages SET title=?, content=?, version=version+1, updated_at=CURRENT_TIMESTAMP "
            "WHERE page_type=? AND entity_id=?",
            (args["title"], args["wiki_content"], page_type, entity_id),
        )
        version = existing[1] + 1
    else:
        conn.execute(
            "INSERT INTO wiki_pages (page_type, entity_id, title, content) VALUES (?, ?, ?, ?)",
            (page_type, entity_id, args["title"], args["wiki_content"]),
        )
        version = 1

    _log(conn, "ingest", entity_id, f"Updated {page_type} page: {args['title'][:80]}")
    conn.commit()

    links = _get_links(conn, page_type, entity_id)
    push_render("render_wiki_page", {
        "page_type": page_type,
        "entity_id": entity_id,
        "title": args["title"],
        "meta": {},
        "content": args["wiki_content"],
        "version": version,
        "links": links,
    })
    return {"success": True, "page_type": page_type, "entity_id": entity_id, "version": version}


def handle_link_entities(args, conn):
    try:
        conn.execute(
            "INSERT OR IGNORE INTO entity_links "
            "(from_type, from_id, to_type, to_id, link_type, context) VALUES (?,?,?,?,?,?)",
            (args["from_type"], args["from_id"], args["to_type"], args["to_id"],
             args["link_type"], args.get("context", "")),
        )
        conn.commit()
    except Exception:
        pass
    push_render("render_entity_link", {
        "from_type": args["from_type"], "from_id": args["from_id"],
        "to_type": args["to_type"], "to_id": args["to_id"],
        "link_type": args["link_type"], "context": args.get("context", ""),
    })
    return {"success": True}


def handle_flag_contradiction(args, conn):
    conn.execute(
        "INSERT INTO contradictions (paper_a, paper_b, topic, description) VALUES (?,?,?,?)",
        (args["paper_a"], args["paper_b"], args["topic"], args["description"]),
    )
    _log(conn, "lint", f"{args['paper_a']}↔{args['paper_b']}", f"Contradiction: {args['topic']}")
    conn.commit()
    push_render("render_contradiction", args)
    return {"success": True}


# ── QUERY ─────────────────────────────────────────────────────────────────────

def handle_get_wiki_page(args, conn):
    conn.row_factory = sqlite3.Row
    page = conn.execute(
        "SELECT * FROM wiki_pages WHERE page_type=? AND entity_id=?",
        (args["page_type"], args["entity_id"]),
    ).fetchone()
    if not page:
        return {"error": f"Page not found: {args['page_type']}/{args['entity_id']}"}
    page = dict(page)
    links = _get_links(conn, args["page_type"], args["entity_id"])
    _log(conn, "query", args["entity_id"], f"Queried {args['page_type']} page")
    conn.commit()
    push_render("render_wiki_page", {**page, "links": links, "meta": {}})
    return {"success": True, "title": page["title"], "version": page["version"], "links_count": len(links)}


def handle_search_wiki(args, conn):
    q = f"%{args['query']}%"
    filters = []
    params = [q, q]
    if args.get("page_type"):
        filters.append("page_type = ?")
        params.append(args["page_type"])
    where = "WHERE (title LIKE ? OR content LIKE ?)"
    if filters:
        where += " AND " + " AND ".join(filters)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        f"SELECT page_type, entity_id, title, version, updated_at FROM wiki_pages {where} ORDER BY updated_at DESC LIMIT 20",
        params,
    ).fetchall()
    results = [dict(r) for r in rows]
    push_render("render_search_results", {"query": args["query"], "results": results})
    return {"results": results}


def handle_get_entity_links(args, conn):
    links = _get_links(conn, args["entity_type"], args["entity_id"])
    push_render("render_entity_links_panel", {"entity_type": args["entity_type"], "entity_id": args["entity_id"], "links": links})
    return {"links": links}


def handle_list_wiki_pages(args, conn):
    page_type = args.get("page_type", "paper")
    limit = args.get("limit", 30)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT page_type, entity_id, title, version, updated_at FROM wiki_pages "
        "WHERE page_type=? ORDER BY updated_at DESC LIMIT ?",
        (page_type, limit),
    ).fetchall()
    return {"pages": [dict(r) for r in rows]}


# ── LINT ──────────────────────────────────────────────────────────────────────

def handle_list_contradictions(args, conn):
    status = args.get("status", "open")
    conn.row_factory = sqlite3.Row
    if status == "all":
        rows = conn.execute("SELECT * FROM contradictions ORDER BY created_at DESC").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM contradictions WHERE status=? ORDER BY created_at DESC", (status,)
        ).fetchall()
    results = [dict(r) for r in rows]
    push_render("render_contradictions_panel", {"items": results})
    return {"contradictions": results}


def handle_resolve_contradiction(args, conn):
    conn.execute(
        "UPDATE contradictions SET status='resolved' WHERE id=?", (args["contradiction_id"],)
    )
    _log(conn, "lint", str(args["contradiction_id"]), "Contradiction resolved")
    conn.commit()
    return {"success": True}


def handle_get_knowledge_log(args, conn):
    limit = args.get("limit", 20)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT operation, entity_id, summary, created_at FROM knowledge_log ORDER BY created_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    entries = [dict(r) for r in rows]
    push_render("render_knowledge_log", {"entries": entries})
    return {"entries": entries}


# ── MCP main loop ─────────────────────────────────────────────────────────────

HANDLERS = {
    "ingest_paper":          handle_ingest_paper,
    "update_wiki_page":      handle_update_wiki_page,
    "link_entities":         handle_link_entities,
    "flag_contradiction":    handle_flag_contradiction,
    "get_wiki_page":         handle_get_wiki_page,
    "search_wiki":           handle_search_wiki,
    "get_entity_links":      handle_get_entity_links,
    "list_wiki_pages":       handle_list_wiki_pages,
    "list_contradictions":   handle_list_contradictions,
    "resolve_contradiction": handle_resolve_contradiction,
    "get_knowledge_log":     handle_get_knowledge_log,
    "clear_panel":           lambda a, c: (push_render("clear_panel", {}), {"success": True})[1],
}


def main():
    conn = get_conn()
    init_db(conn)

    while True:
        msg = read_message()
        if msg is None:
            break
        method = msg.get("method", "")
        msg_id = msg.get("id")

        if method == "initialize":
            write_message({
                "jsonrpc": "2.0", "id": msg_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "pmc-wiki", "version": "2.0.0"},
                },
            })
        elif method == "notifications/initialized":
            pass
        elif method == "tools/list":
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = msg.get("params", {})
            name = params.get("name")
            tool_args = params.get("arguments", {})
            handler = HANDLERS.get(name)
            try:
                if handler is None:
                    raise ValueError(f"Unknown tool: {name}")
                result = handler(tool_args, conn)
                write_message({
                    "jsonrpc": "2.0", "id": msg_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]},
                })
            except Exception as e:
                write_message({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32603, "message": str(e)}})
        elif method == "ping":
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": {}})


if __name__ == "__main__":
    main()
