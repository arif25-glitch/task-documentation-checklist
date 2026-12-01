#!/usr/bin/env python3
"""Checklist app: lists, items with pass/fail status, and evidence attachments."""

import hashlib
import json
import os
import re
import sqlite3
import threading
import uuid

import pdf_export
import share
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("CHECKLIST_DB") or os.path.join(BASE, "data.db")
STATIC_DIR = os.path.join(BASE, "static")
UPLOAD_DIR = os.environ.get("CHECKLIST_UPLOADS") or os.path.join(BASE, "uploads")
KANBAN_DB = os.environ.get("CHECKLIST_KANBAN_DB", "/root/.hermes/kanban.db")
LOCK = threading.Lock()

MAX_UPLOAD = 12 * 1024 * 1024
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
EXT_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
STATUSES = ("pending", "pass", "fail")

SCHEMA = """
CREATE TABLE IF NOT EXISTS lists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    list_id INTEGER NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    status_at TEXT,
    kanban_task_id TEXT,
    archived_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_items_list ON items(list_id, position, id);
CREATE TABLE IF NOT EXISTS sections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    list_id INTEGER NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
    parent_id INTEGER REFERENCES sections(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_sections_list ON sections(list_id, position, id);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    file TEXT NOT NULL,
    name TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'ui',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_att_item ON attachments(item_id, id);
"""

# Stable order: rows never jump when a verdict is set, so a test run keeps its place.
ORDER = "position, id"


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrate(conn):
    """Move a done/undone item table onto the status model."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
    if not cols or "status" in cols:
        return
    conn.execute("ALTER TABLE items RENAME TO items_old")
    conn.execute(
        """CREATE TABLE items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            list_id INTEGER NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
            text TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            position INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            status_at TEXT
        )"""
    )
    conn.execute(
        """INSERT INTO items (id, list_id, text, note, status, position, created_at, status_at)
           SELECT id, list_id, text, note,
                  CASE WHEN done = 1 THEN 'pass' ELSE 'pending' END,
                  position, created_at, done_at
           FROM items_old"""
    )
    conn.execute("DROP TABLE items_old")


def init_db():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    conn = connect()
    with conn:
        migrate(conn)
        conn.executescript(SCHEMA)
        conn.execute("DROP TABLE IF EXISTS messages")
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
        if "section_id" not in cols:
            conn.execute("ALTER TABLE items ADD COLUMN section_id INTEGER")
        if "kanban_task_id" not in cols:
            conn.execute("ALTER TABLE items ADD COLUMN kanban_task_id TEXT")
        if "archived_at" not in cols:
            conn.execute("ALTER TABLE items ADD COLUMN archived_at TEXT")
        scols = {r["name"] for r in conn.execute("PRAGMA table_info(sections)")}
        if "parent_id" not in scols:
            conn.execute("ALTER TABLE sections ADD COLUMN parent_id INTEGER")
    conn.close()


def attachment_dict(row):
    return {
        "id": row["id"],
        "url": "/uploads/" + row["file"],
        "name": row["name"],
        "mime": row["mime"],
        "size": row["size"],
        "source": row["source"],
    }


def kanban_cards():
    """Open cards from the Hermes kanban board, read-only. Never writes to it."""
    empty = {"available": False, "cards": []}
    if not os.path.isfile(KANBAN_DB):
        return empty
    try:
        conn = sqlite3.connect(f"file:{KANBAN_DB}?mode=ro", uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, title, status, priority, assignee, block_kind "
            "FROM tasks WHERE status NOT IN ('done', 'archived') "
            "ORDER BY priority DESC, created_at DESC"
        ).fetchall()
        conn.close()
    except sqlite3.Error as exc:
        return {**empty, "error": str(exc)}
    return {
        "available": True,
        "cards": [
            {
                "id": r["id"],
                "title": r["title"],
                "status": r["status"],
                "priority": r["priority"],
                "assignee": r["assignee"],
                "block_kind": r["block_kind"],
            }
            for r in rows
        ],
    }


def archive_rows(list_id=None, query="", limit=200):
    """Archived items, newest first, with their list and section names."""
    conn = connect()
    sql = (
        "SELECT i.id, i.list_id, i.text, i.note, i.status, i.status_at, i.archived_at, "
        "i.kanban_task_id, l.name AS list_name, s.name AS section_name, "
        "(SELECT COUNT(*) FROM attachments a WHERE a.item_id = i.id) AS files "
        "FROM items i JOIN lists l ON l.id = i.list_id "
        "LEFT JOIN sections s ON s.id = i.section_id "
        "WHERE i.archived_at IS NOT NULL"
    )
    params = []
    if list_id:
        sql += " AND i.list_id = ?"
        params.append(int(list_id))
    if query:
        sql += " AND (i.text LIKE ? OR i.note LIKE ? OR l.name LIKE ? OR s.name LIKE ?)"
        like = f"%{query}%"
        params += [like, like, like, like]
    sql += " ORDER BY i.archived_at DESC, i.id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    rows = [dict(r) for r in conn.execute(sql, params)]
    conn.close()
    return rows


def archive_passed(list_id):
    """Move a list's passed items into the archive; returns how many moved."""
    conn = connect()
    with conn:
        cur = conn.execute(
            "UPDATE items SET archived_at = datetime('now') "
            "WHERE list_id = ? AND status = 'pass' AND archived_at IS NULL",
            (int(list_id),),
        )
        moved = cur.rowcount
    conn.close()
    return moved


def state():
    conn = connect()
    lists = []
    for row in conn.execute("SELECT id, name FROM lists ORDER BY position, id"):
        sections = [
            {"id": s["id"], "name": s["name"], "parent_id": s["parent_id"]}
            for s in conn.execute(
                "SELECT id, name, parent_id FROM sections WHERE list_id = ? "
                "ORDER BY position, id",
                (row["id"],),
            )
        ]
        items = []
        for it in conn.execute(
            f"SELECT id, text, note, status, position, created_at, status_at, section_id, "
            f"kanban_task_id "
            f"FROM items WHERE list_id = ? AND archived_at IS NULL ORDER BY {ORDER}",
            (row["id"],),
        ):
            item = dict(it)
            item["attachments"] = [
                attachment_dict(a)
                for a in conn.execute(
                    "SELECT id, file, name, mime, size, source FROM attachments "
                    "WHERE item_id = ? ORDER BY id",
                    (it["id"],),
                )
            ]
            items.append(item)
        archived = conn.execute(
            "SELECT COUNT(*) FROM items WHERE list_id = ? AND archived_at IS NOT NULL",
            (row["id"],),
        ).fetchone()[0]
        lists.append(
            {
                "id": row["id"],
                "name": row["name"],
                "sections": sections,
                "items": items,
                "archived": archived,
            }
        )
    conn.close()
    return {"lists": lists}


def payload(list_id=None):
    data = state()
    lists = data["lists"]
    if list_id is not None:
        lists = [lst for lst in lists if lst["id"] == list_id]
    digest = hashlib.md5(
        json.dumps({"lists": lists}, sort_keys=True, default=str).encode()
    ).hexdigest()
    return {"version": digest, "lists": lists}


class Handler(BaseHTTPRequestHandler):
    server_version = "checklist/3.0"

    def log_message(self, fmt, *args):
        pass

    TUNNEL = ".trycloudflare.com"

    def through_tunnel(self):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host.endswith(self.TUNNEL)

    def share_token(self, query):
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "share" and value:
                return value
        return (parse_qs(query).get("t") or [""])[0]

    def share_scope(self):
        """List id this public link is limited to, or None for the owner."""
        if not self.through_tunnel():
            return None
        return share.scope(self.share_token(self.path_parts()[1]))

    def gate(self, query=""):
        """Public tunnel traffic is read-only and must carry the share token."""
        if not self.through_tunnel():
            return False
        if self.command != "GET":
            self.send_json({"error": "read only"}, 403)
            return True
        token = self.share_token(query)
        if share.check(token):
            if "t=" in query:
                self.send_response(302)
                self.send_header("Set-Cookie", f"share={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400")
                self.send_header("Location", self.path_parts()[0])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return True
            return False
        self.send_bytes(
            b"<!doctype html><meta charset=utf-8><title>Link inactive</title>"
            b"<body style='font:16px/1.5 system-ui;padding:3rem;color:#1a1a1a'>"
            b"<h1>This link is not active</h1><p>Ask for a fresh share link.</p>",
            "text/html; charset=utf-8",
            403,
        )
        return True

    def send_json(self, payload, code=200):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_pdf(self, list_id):
        lst = next((l for l in state()["lists"] if l["id"] == list_id), None)
        if lst is None:
            return self.send_json({"error": "list not found"}, 404)
        try:
            body = pdf_export.build_pdf(lst)
        except Exception as exc:  # noqa: BLE001 - surface the reason to the client
            return self.send_json({"error": f"pdf export failed: {exc}"}, 500)
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f'attachment; filename="{pdf_export.filename_for(lst)}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode())
        except (ValueError, UnicodeDecodeError):
            return {}

    def path_parts(self):
        parsed = urlsplit(self.path)
        return parsed.path.rstrip("/") or "/", parsed.query

    def send_bytes(self, body, ctype, code=200, cache="no-cache"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    # --- static ---

    def serve_static(self, path):
        rel = path.lstrip("/") or "index.html"
        target = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not target.startswith(STATIC_DIR + os.sep) and target != STATIC_DIR:
            return self.send_json({"error": "forbidden"}, 403)
        if not os.path.isfile(target):
            return self.send_json({"error": "not found"}, 404)
        ext = os.path.splitext(target)[1]
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".ico": "image/x-icon",
        }.get(ext, "application/octet-stream")
        with open(target, "rb") as fh:
            body = fh.read()
        self.send_bytes(body, ctype)

    def serve_upload(self, path):
        name = path.split("/")[-1]
        if not re.fullmatch(r"[a-f0-9]{32}\.(png|jpg|jpeg|gif|webp)", name):
            return self.send_json({"error": "not found"}, 404)
        scope = getattr(self, "scope", None)
        if scope is not None:
            conn = connect()
            row = conn.execute(
                "SELECT i.list_id FROM attachments a JOIN items i ON i.id = a.item_id "
                "WHERE a.file = ?",
                (name,),
            ).fetchone()
            conn.close()
            if not row or row[0] != scope:
                return self.send_json({"error": "not found"}, 404)
        target = os.path.join(UPLOAD_DIR, name)
        if not os.path.isfile(target):
            return self.send_json({"error": "not found"}, 404)
        with open(target, "rb") as fh:
            body = fh.read()
        ext = os.path.splitext(name)[1]
        self.send_bytes(body, EXT_MIME[ext], cache="public, max-age=31536000, immutable")

    # --- verbs ---

    def do_GET(self):
        path, query = self.path_parts()
        if self.gate(query):
            return
        scope = self.share_scope()
        self.scope = scope
        if path == "/api/state":
            return self.send_json(payload(scope))
        if path == "/api/version":
            return self.send_json({"version": payload(scope)["version"]})
        if path == "/api/kanban":
            if scope is not None:
                return self.send_json({"error": "not found"}, 404)
            return self.send_json(kanban_cards())
        if path == "/api/health":
            return self.send_json({"ok": True})
        if path == "/api/session":
            info = share.status()
            if self.through_tunnel():
                lst = next(
                    (l for l in state()["lists"] if l["id"] == info.get("list_id")), None
                )
                return self.send_json(
                    {
                        "view_only": True,
                        "share": {
                            "active": True,
                            "list_id": info.get("list_id"),
                            "list_name": lst["name"] if lst else None,
                        },
                    }
                )
            return self.send_json({"view_only": False, "share": info})
        if path == "/api/share":
            info = share.status()
            if info.get("active"):
                lst = next(
                    (l for l in state()["lists"] if l["id"] == info.get("list_id")), None
                )
                info["list_name"] = lst["name"] if lst else None
            if not self.through_tunnel() and info.get("active"):
                info["url"] = f"{info['url']}/?t={info['token']}"
            else:
                info.pop("token", None)
            return self.send_json(info)
        if path == "/api/archive":
            qs = parse_qs(query)
            list_filter = scope if scope is not None else (qs.get("list_id") or [None])[0]
            return self.send_json(
                {
                    "items": archive_rows(
                        list_filter,
                        (qs.get("q") or [""])[0].strip(),
                        (qs.get("limit") or ["200"])[0],
                    )
                }
            )
        m = re.fullmatch(r"/api/lists/(\d+)/pdf", path)
        if m:
            list_id = int(m.group(1))
            if scope is not None and list_id != scope:
                return self.send_json({"error": "not found"}, 404)
            return self.send_pdf(list_id)
        if path.startswith("/uploads/"):
            return self.serve_upload(path)
        if path.startswith("/api/"):
            return self.send_json({"error": "not found"}, 404)
        if path == "/":
            return self.serve_static("index.html")
        return self.serve_static(path)

    def do_POST(self):
        path, query = self.path_parts()
        if self.gate(query):
            return

        m = re.fullmatch(r"/api/items/(\d+)/attachments", path)
        if m:
            return self.upload(m.group(1))

        data = self.read_json()

        if path == "/api/items":
            text = (data.get("text") or "").strip()
            list_id = data.get("list_id")
            if not text or not list_id:
                return self.send_json({"error": "text and list_id required"}, 400)
            conn = connect()
            with conn:
                pos = conn.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 FROM items WHERE list_id = ?",
                    (list_id,),
                ).fetchone()[0]
                section_id = data.get("section_id")
                if section_id is not None:
                    owned = conn.execute(
                        "SELECT id FROM sections WHERE id = ? AND list_id = ?",
                        (section_id, list_id),
                    ).fetchone()
                    if not owned:
                        section_id = None
                kanban_task_id = data.get("kanban_task_id")
                if kanban_task_id is not None and not re.fullmatch(
                    r"t_[0-9a-f]{8}", str(kanban_task_id)
                ):
                    kanban_task_id = None
                cur = conn.execute(
                    "INSERT INTO items (list_id, text, section_id, position, kanban_task_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (list_id, text, section_id, pos, kanban_task_id),
                )
                item_id = cur.lastrowid
            conn.close()
            return self.send_json({"id": item_id}, 201)

        if path == "/api/lists":
            name = (data.get("name") or "").strip()
            if not name:
                return self.send_json({"error": "name required"}, 400)
            conn = connect()
            with conn:
                pos = conn.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 FROM lists"
                ).fetchone()[0]
                cur = conn.execute(
                    "INSERT INTO lists (name, position) VALUES (?, ?)", (name, pos)
                )
                list_id = cur.lastrowid
            conn.close()
            return self.send_json({"id": list_id}, 201)

        m = re.fullmatch(r"/api/lists/(\d+)/sections", path)
        if m:
            list_id = int(m.group(1))
            name = (data.get("name") or "").strip()
            if not name:
                return self.send_json({"error": "name required"}, 400)
            if len(name) > 60:
                return self.send_json({"error": "name too long"}, 400)
            conn = connect()
            if not conn.execute(
                "SELECT id FROM lists WHERE id = ?", (list_id,)
            ).fetchone():
                conn.close()
                return self.send_json({"error": "no such list"}, 404)
            parent_id = data.get("parent_id")
            if parent_id not in (None, "", 0):
                try:
                    parent_id = int(parent_id)
                except (TypeError, ValueError):
                    conn.close()
                    return self.send_json({"error": "bad parent_id"}, 400)
                parent = conn.execute(
                    "SELECT id, parent_id FROM sections WHERE id = ? AND list_id = ?",
                    (parent_id, list_id),
                ).fetchone()
                if not parent:
                    conn.close()
                    return self.send_json({"error": "no such parent section"}, 404)
                if parent["parent_id"] is not None:
                    conn.close()
                    return self.send_json(
                        {"error": "sub-sections cannot be nested further"}, 400
                    )
            else:
                parent_id = None
            with conn:
                pos = conn.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 FROM sections "
                    "WHERE list_id = ? AND parent_id IS ?",
                    (list_id, parent_id),
                ).fetchone()[0]
                cur = conn.execute(
                    "INSERT INTO sections (list_id, parent_id, name, position) "
                    "VALUES (?, ?, ?, ?)",
                    (list_id, parent_id, name, pos),
                )
                section_id = cur.lastrowid
            conn.close()
            return self.send_json({"id": section_id}, 201)

        if path == "/api/share":
            share_list = data.get("list_id")
            if share_list is not None:
                if not any(l["id"] == share_list for l in state()["lists"]):
                    return self.send_json({"error": "list not found"}, 404)
            try:
                info = share.start(share_list)
            except Exception as exc:
                return self.send_json({"error": f"could not start tunnel: {exc}"}, 500)
            return self.send_json(
                {
                    "active": True,
                    "url": f"{info['url']}/?t={info['token']}",
                    "started_at": info["started_at"],
                    "list_id": info.get("list_id"),
                }
            )

        m = re.fullmatch(r"/api/lists/(\d+)/archive", path)
        if m:
            return self.send_json({"archived": archive_passed(int(m.group(1)))})

        if path == "/api/archive/restore":
            ids = [int(i) for i in (data.get("ids") or []) if str(i).isdigit()]
            if not ids:
                return self.send_json({"error": "ids required"}, 400)
            conn = connect()
            with conn:
                conn.executemany(
                    "UPDATE items SET archived_at = NULL WHERE id = ?",
                    [(i,) for i in ids],
                )
            conn.close()
            return self.send_json({"restored": len(ids)})

        if path == "/api/clear-done":
            # Legacy name: passed items are archived now, never deleted.
            list_id = data.get("list_id")
            if not list_id:
                return self.send_json({"error": "list_id required"}, 400)
            return self.send_json({"ok": True, "archived": archive_passed(int(list_id))})

        return self.send_json({"error": "not found"}, 404)

    def upload(self, item_id):
        item_id = int(item_id)
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return self.send_json({"error": "empty upload"}, 400)
        if length > MAX_UPLOAD:
            return self.send_json({"error": "file too large (12MB max)"}, 413)

        name = unquote(self.headers.get("X-Filename") or "image.png")
        name = os.path.basename(name).strip() or "image.png"
        ext = os.path.splitext(name)[1].lower()
        if ext not in IMAGE_EXT:
            return self.send_json({"error": "only png, jpg, gif, webp"}, 415)

        conn = connect()
        if not conn.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
            conn.close()
            return self.send_json({"error": "no such item"}, 404)

        body = self.rfile.read(length)
        if len(body) != length:
            conn.close()
            return self.send_json({"error": "short read"}, 400)

        stored = uuid.uuid4().hex + ext
        with open(os.path.join(UPLOAD_DIR, stored), "wb") as fh:
            fh.write(body)

        source = "agent" if (self.headers.get("X-Source") or "").lower() == "agent" else "ui"
        with conn:
            cur = conn.execute(
                "INSERT INTO attachments (item_id, file, name, mime, size, source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (item_id, stored, name, EXT_MIME[ext], len(body), source),
            )
            att = conn.execute(
                "SELECT id, file, name, mime, size, source FROM attachments WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
        conn.close()
        return self.send_json(attachment_dict(att), 201)

    def do_PATCH(self):
        path, query = self.path_parts()
        if self.gate(query):
            return

        m = re.fullmatch(r"/api/lists/(\d+)", path)
        if m:
            data = self.read_json()
            name = (data.get("name") or "").strip()
            if not name:
                return self.send_json({"error": "name cannot be empty"}, 400)
            if len(name) > 60:
                return self.send_json({"error": "name too long"}, 400)
            conn = connect()
            with conn:
                cur = conn.execute(
                    "UPDATE lists SET name = ? WHERE id = ?", (name, int(m.group(1)))
                )
            conn.close()
            if cur.rowcount == 0:
                return self.send_json({"error": "not found"}, 404)
            return self.send_json({"ok": True})

        m = re.fullmatch(r"/api/sections/(\d+)", path)
        if m:
            data = self.read_json()
            name = (data.get("name") or "").strip()
            if not name:
                return self.send_json({"error": "name cannot be empty"}, 400)
            if len(name) > 60:
                return self.send_json({"error": "name too long"}, 400)
            conn = connect()
            with conn:
                cur = conn.execute(
                    "UPDATE sections SET name = ? WHERE id = ?",
                    (name, int(m.group(1))),
                )
            conn.close()
            if cur.rowcount == 0:
                return self.send_json({"error": "not found"}, 404)
            return self.send_json({"ok": True})

        m = re.fullmatch(r"/api/items/(\d+)", path)
        if not m:
            return self.send_json({"error": "not found"}, 404)
        item_id = int(m.group(1))
        data = self.read_json()
        sets, values = [], []
        if "text" in data:
            text = (data.get("text") or "").strip()
            if not text:
                return self.send_json({"error": "text cannot be empty"}, 400)
            sets.append("text = ?")
            values.append(text)
        if "note" in data:
            sets.append("note = ?")
            values.append(data.get("note") or "")
        if "section_id" in data:
            sets.append("section_id = ?")
            values.append(data.get("section_id") or None)
        if "kanban_task_id" in data:
            task_id = data.get("kanban_task_id")
            if task_id in (None, ""):
                sets.append("kanban_task_id = NULL")
            elif re.fullmatch(r"t_[0-9a-f]{8}", str(task_id)):
                sets.append("kanban_task_id = ?")
                values.append(str(task_id))
            else:
                return self.send_json({"error": "kanban_task_id must look like t_xxxxxxxx"}, 400)
        if "status" in data:
            status = (data.get("status") or "").strip().lower()
            if status not in STATUSES:
                return self.send_json({"error": "status must be pending, pass or fail"}, 400)
            sets.append("status = ?")
            values.append(status)
            sets.append(
                "status_at = " + ("NULL" if status == "pending" else "datetime('now')")
            )
        if not sets:
            return self.send_json({"error": "nothing to update"}, 400)
        values.append(item_id)
        conn = connect()
        with conn:
            cur = conn.execute(
                f"UPDATE items SET {', '.join(sets)} WHERE id = ?", values
            )
        conn.close()
        if cur.rowcount == 0:
            return self.send_json({"error": "not found"}, 404)
        return self.send_json({"ok": True})

    def do_DELETE(self):
        path, query = self.path_parts()
        if self.gate(query):
            return

        if path == "/api/share":
            return self.send_json(share.stop())

        m = re.fullmatch(r"/api/lists/(\d+)", path)
        if m:
            conn = connect()
            files = [
                r["file"]
                for r in conn.execute(
                    "SELECT a.file FROM attachments a JOIN items i ON i.id = a.item_id "
                    "WHERE i.list_id = ?",
                    (int(m.group(1)),),
                )
            ]
            with conn:
                cur = conn.execute("DELETE FROM lists WHERE id = ?", (int(m.group(1)),))
            conn.close()
            if cur.rowcount == 0:
                return self.send_json({"error": "not found"}, 404)
            for f in files:
                self.drop_file(f)
            return self.send_json({"ok": True})

        m = re.fullmatch(r"/api/sections/(\d+)", path)
        if m:
            section_id = int(m.group(1))
            conn = connect()
            with conn:
                cur = conn.execute("DELETE FROM sections WHERE id = ?", (section_id,))
                if cur.rowcount:
                    conn.execute(
                        "UPDATE items SET section_id = NULL WHERE section_id = ?",
                        (section_id,),
                    )
                    conn.execute(
                        "UPDATE sections SET parent_id = NULL WHERE parent_id = ?",
                        (section_id,),
                    )
            conn.close()
            if cur.rowcount == 0:
                return self.send_json({"error": "not found"}, 404)
            return self.send_json({"ok": True})

        m = re.fullmatch(r"/api/items/(\d+)", path)
        if m:
            conn = connect()
            files = [
                r["file"]
                for r in conn.execute(
                    "SELECT file FROM attachments WHERE item_id = ?", (int(m.group(1)),)
                )
            ]
            with conn:
                cur = conn.execute("DELETE FROM items WHERE id = ?", (int(m.group(1)),))
            conn.close()
            for f in files:
                self.drop_file(f)
            if cur.rowcount == 0:
                return self.send_json({"error": "not found"}, 404)
            return self.send_json({"ok": True})

        m = re.fullmatch(r"/api/attachments/(\d+)", path)
        if not m:
            return self.send_json({"error": "not found"}, 404)
        conn = connect()
        row = conn.execute(
            "SELECT file FROM attachments WHERE id = ?", (int(m.group(1)),)
        ).fetchone()
        if not row:
            conn.close()
            return self.send_json({"error": "not found"}, 404)
        with conn:
            conn.execute("DELETE FROM attachments WHERE id = ?", (int(m.group(1)),))
        conn.close()
        self.drop_file(row["file"])
        return self.send_json({"ok": True})

    @staticmethod
    def drop_file(name):
        try:
            os.remove(os.path.join(UPLOAD_DIR, os.path.basename(name)))
        except OSError:
            pass


def main():
    init_db()
    port = int(os.environ.get("CHECKLIST_PORT", "8090"))
    host = os.environ.get("CHECKLIST_HOST", "127.0.0.1")
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"checklist listening on http://{host}:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
