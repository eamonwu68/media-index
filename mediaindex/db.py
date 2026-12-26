# -*- coding: utf-8 -*-
"""SQLite storage for MediaIndex.

Design notes
------------
* `assets` describes one file. `shots` describes a time range inside it.
  An image has exactly one shot (0..0). Video later fills many shots with
  real start/end milliseconds, so the same search layer works for both.
* Tags are normalised into `tags` + `shot_tags`. The JSON projection is kept
  in `shots.analysis_json` and `assets.analysis_json` for convenience.
* `embeddings` is reserved for the vector step (CLIP / SigLIP). It records
  the embedding model and dimension next to each vector.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from . import config

SCHEMA = r"""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    types TEXT NOT NULL DEFAULT '["image"]',
    include TEXT NOT NULL DEFAULT '["*.png","*.jpg","*.jpeg","*.webp","*.bmp"]',
    exclude TEXT NOT NULL DEFAULT '[]',
    recursive INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_scan_at TEXT
);

CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    path TEXT NOT NULL UNIQUE,
    rel_path TEXT,
    filename TEXT NOT NULL,
    ext TEXT,
    media_type TEXT NOT NULL DEFAULT 'image',
    size_bytes INTEGER,
    mtime_ns INTEGER,
    width INTEGER,
    height INTEGER,
    duration_ms INTEGER,
    fps REAL,
    orientation TEXT,
    sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    thumb_path TEXT,
    caption TEXT,
    summary TEXT,
    ocr_text TEXT,
    analysis_json TEXT,
    model TEXT,
    prompt_version TEXT,
    analyzed_at TEXT,
    elapsed_ms INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assets_source ON assets(source_id);
CREATE INDEX IF NOT EXISTS idx_assets_status ON assets(status);

CREATE TABLE IF NOT EXISTS shots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL DEFAULT 0,
    start_ms INTEGER NOT NULL DEFAULT 0,
    end_ms INTEGER NOT NULL DEFAULT 0,
    keyframe_ms INTEGER,
    thumb_path TEXT,
    caption TEXT,
    summary TEXT,
    ocr_text TEXT,
    analysis_json TEXT,
    tags_text TEXT,
    model TEXT,
    prompt_version TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(asset_id, idx)
);
CREATE INDEX IF NOT EXISTS idx_shots_asset ON shots(asset_id);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'keyword',
    normalized TEXT NOT NULL,
    UNIQUE(name, category)
);

CREATE TABLE IF NOT EXISTS shot_tags (
    shot_id INTEGER NOT NULL REFERENCES shots(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (shot_id, tag_id)
);

CREATE TABLE IF NOT EXISTS embeddings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_type TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(owner_type, owner_id, model)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    message TEXT NOT NULL,
    asset_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(id DESC);
"""

_init_lock = threading.Lock()
_initialised = False


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(config.DB_PATH), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_storage() -> None:
    """Create data folders / schema / defaults. Safe to call repeatedly."""
    global _initialised
    with _init_lock:
        if _initialised:
            return
        for folder in (config.DATA_DIR, config.THUMBS_DIR, config.LOGS_DIR):
            folder.mkdir(parents=True, exist_ok=True)
        conn = connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            for key, value in config.DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                    (key, json.dumps(value, ensure_ascii=False)),
                )
            # An interrupted run leaves "processing" behind. Make it pending again.
            cur = conn.execute(
                "UPDATE assets SET status='pending', updated_at=? WHERE status='processing'",
                (now_iso(),),
            )
            if cur.rowcount:
                _insert_event(conn, "info", "上次分析被中断，%d 个素材已重新排队" % cur.rowcount)
            conn.commit()
            # First-run source: the folder the user explicitly asked to index.
            if conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0:
                first = Path(config.FIRST_SOURCE_PATH)
                if first.is_dir():
                    conn.execute(
                        """INSERT INTO sources(name, path, types, include, exclude, recursive, enabled, created_at)
                           VALUES(?, ?, ?, ?, ?, 1, 1, ?)""",
                        (
                            config.FIRST_SOURCE_NAME,
                            str(first),
                            json.dumps(["image"], ensure_ascii=False),
                            json.dumps(config.DEFAULT_INCLUDE, ensure_ascii=False),
                            json.dumps(config.DEFAULT_EXCLUDE, ensure_ascii=False),
                            now_iso(),
                        ),
                    )
                    conn.commit()
        finally:
            conn.close()
        _initialised = True


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------
def get_settings(conn: sqlite3.Connection | None = None) -> dict:
    own = conn is None
    if own:
        conn = connect()
    try:
        result = dict(config.DEFAULT_SETTINGS)
        for row in conn.execute("SELECT key, value FROM settings").fetchall():
            if row["key"] in config.ALLOWED_SETTINGS:
                try:
                    result[row["key"]] = json.loads(row["value"])
                except Exception:
                    pass
        return result
    finally:
        if own:
            conn.close()


def save_settings(patch: dict) -> dict:
    conn = connect()
    try:
        for key, value in patch.items():
            if key not in config.ALLOWED_SETTINGS:
                continue
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )
        conn.commit()
        return get_settings(conn)
    finally:
        conn.close()


# --------------------------------------------------------------------------
# events / logs
# --------------------------------------------------------------------------
def _insert_event(conn: sqlite3.Connection, level: str, message: str, asset_id: int | None = None) -> None:
    conn.execute(
        "INSERT INTO events(ts, level, message, asset_id) VALUES(?, ?, ?, ?)",
        (now_iso(), level, message[:2000], asset_id),
    )


def log_event(level: str, message: str, asset_id: int | None = None) -> None:
    conn = connect()
    try:
        _insert_event(conn, level, message, asset_id)
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def get_events(limit: int = 40) -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT id, ts, level, message, asset_id FROM events ORDER BY id DESC LIMIT ?",
            (max(1, min(limit, 200)),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# --------------------------------------------------------------------------
# sources
# --------------------------------------------------------------------------
def _source_row(row: sqlite3.Row, counts: dict | None = None) -> dict:
    data = dict(row)
    for key in ("types", "include", "exclude"):
        try:
            data[key] = json.loads(data[key] or "[]")
        except Exception:
            data[key] = []
    data["recursive"] = bool(data["recursive"])
    data["enabled"] = bool(data["enabled"])
    if counts is not None:
        data["stats"] = counts
    return data


def source_counts(source_id: int, conn: sqlite3.Connection | None = None) -> dict:
    own = conn is None
    if own:
        conn = connect()
    try:
        stats = {"total": 0, "done": 0, "pending": 0, "processing": 0, "failed": 0, "missing": 0}
        for row in conn.execute(
            "SELECT status, COUNT(*) AS c FROM assets WHERE source_id=? GROUP BY status", (source_id,)
        ).fetchall():
            stats[row["status"]] = row["c"]
            stats["total"] += row["c"]
        return stats
    finally:
        if own:
            conn.close()


def list_sources(conn: sqlite3.Connection | None = None) -> list[dict]:
    own = conn is None
    if own:
        conn = connect()
    try:
        return [
            _source_row(r, source_counts(r["id"], conn))
            for r in conn.execute("SELECT * FROM sources ORDER BY id").fetchall()
        ]
    finally:
        if own:
            conn.close()


def get_source(source_id: int, conn: sqlite3.Connection | None = None) -> dict | None:
    own = conn is None
    if own:
        conn = connect()
    try:
        row = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        return _source_row(row, source_counts(source_id, conn)) if row else None
    finally:
        if own:
            conn.close()


def create_source(data: dict) -> dict:
    conn = connect()
    try:
        cur = conn.execute(
            """INSERT INTO sources(name, path, types, include, exclude, recursive, enabled, created_at)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                data["name"],
                data["path"],
                json.dumps(data.get("types", ["image"]), ensure_ascii=False),
                json.dumps(data.get("include", config.DEFAULT_INCLUDE), ensure_ascii=False),
                json.dumps(data.get("exclude", config.DEFAULT_EXCLUDE), ensure_ascii=False),
                1 if data.get("recursive", True) else 0,
                1 if data.get("enabled", True) else 0,
                now_iso(),
            ),
        )
        conn.commit()
        return _source_row(conn.execute("SELECT * FROM sources WHERE id=?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


def update_source(source_id: int, data: dict) -> dict | None:
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        if not row:
            return None
        merged = _source_row(row)
        merged.update({k: v for k, v in data.items() if k in {
            "name", "path", "types", "include", "exclude", "recursive", "enabled"
        }})
        conn.execute(
            """UPDATE sources SET name=?, path=?, types=?, include=?, exclude=?, recursive=?, enabled=?
               WHERE id=?""",
            (
                merged["name"],
                merged["path"],
                json.dumps(merged["types"], ensure_ascii=False),
                json.dumps(merged["include"], ensure_ascii=False),
                json.dumps(merged["exclude"], ensure_ascii=False),
                1 if merged["recursive"] else 0,
                1 if merged["enabled"] else 0,
                source_id,
            ),
        )
        conn.commit()
        return get_source(source_id, conn)
    finally:
        conn.close()


def delete_source(source_id: int) -> bool:
    conn = connect()
    try:
        cur = conn.execute("DELETE FROM sources WHERE id=?", (source_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# --------------------------------------------------------------------------
# stats
# --------------------------------------------------------------------------
def get_stats(conn: sqlite3.Connection | None = None) -> dict:
    own = conn is None
    if own:
        conn = connect()
    try:
        stats = {
            "total": 0, "done": 0, "pending": 0, "processing": 0,
            "failed": 0, "missing": 0, "images": 0, "videos": 0,
            "bytes_done": 0, "last_analyzed_at": None,
        }
        for row in conn.execute("SELECT status, COUNT(*) AS c FROM assets GROUP BY status").fetchall():
            stats[row["status"]] = row["c"]
            stats["total"] += row["c"]
        for row in conn.execute("SELECT media_type, COUNT(*) AS c FROM assets GROUP BY media_type").fetchall():
            if row["media_type"] == "image":
                stats["images"] = row["c"]
            elif row["media_type"] == "video":
                stats["videos"] = row["c"]
        row = conn.execute(
            "SELECT COALESCE(SUM(size_bytes),0) AS b, MAX(analyzed_at) AS last FROM assets WHERE status='done'"
        ).fetchone()
        stats["bytes_done"] = row["b"] or 0
        stats["last_analyzed_at"] = row["last"]
        return stats
    finally:
        if own:
            conn.close()


# --------------------------------------------------------------------------
# assets
# --------------------------------------------------------------------------
def asset_to_card(row: sqlite3.Row) -> dict:
    data = dict(row)
    analysis = None
    if data.get("analysis_json"):
        try:
            analysis = json.loads(data["analysis_json"])
        except Exception:
            analysis = None
    path = data.get("path") or ""
    return {
        "id": data["id"],
        "source_id": data["source_id"],
        "filename": data["filename"],
        "rel_path": data.get("rel_path"),
        "path": path,
        "ext": data.get("ext"),
        "media_type": data.get("media_type"),
        "size_bytes": data.get("size_bytes"),
        "width": data.get("width"),
        "height": data.get("height"),
        "orientation": data.get("orientation"),
        "status": data["status"],
        "error": data.get("error"),
        "attempts": data.get("attempts"),
        "caption": data.get("caption"),
        "summary": data.get("summary"),
        "ocr_text": data.get("ocr_text"),
        "analysis": analysis,
        "model": data.get("model"),
        "prompt_version": data.get("prompt_version"),
        "analyzed_at": data.get("analyzed_at"),
        "elapsed_ms": data.get("elapsed_ms"),
        "mtime_ns": data.get("mtime_ns"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "thumb_url": "/api/assets/%d/thumb?v=%s" % (data["id"], str(data.get("updated_at") or "")[:19]),
    }


def get_asset(asset_id: int, conn: sqlite3.Connection | None = None) -> dict | None:
    own = conn is None
    if own:
        conn = connect()
    try:
        row = conn.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
        return asset_to_card(row) if row else None
    finally:
        if own:
            conn.close()


def _search_clause(q: str) -> tuple[str, list]:
    """Token AND search across caption, summary, OCR and tag text.

    Chinese has no spaces, so a whole query is also tried as a substring.
    """
    q = (q or "").strip()
    if not q:
        return "", []
    terms = [t for t in q.split() if t][:12]
    clauses, params = [], []
    for term in terms:
        like = "%" + term.replace("%", r"\%").replace("_", r"\_") + "%"
        clauses.append(
            "(a.caption LIKE ? ESCAPE '\\' OR a.summary LIKE ? ESCAPE '\\' OR "
            "a.ocr_text LIKE ? ESCAPE '\\' OR COALESCE(s.tags_text,'') LIKE ? ESCAPE '\\' "
            "OR a.filename LIKE ? ESCAPE '\\')"
        )
        params.extend([like, like, like, like, like])
    return " AND " + " AND ".join(clauses), params


def list_assets(
    *,
    limit: int = 30,
    offset: int = 0,
    status: str | None = "done",
    source_id: int | None = None,
    q: str = "",
    usage: str = "",
    tag: str = "",
) -> dict:
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    where = ["1=1"]
    params: list = []
    if status and status != "all":
        if status == "queue":
            where.append("a.status IN ('pending','processing')")
        else:
            where.append("a.status = ?")
            params.append(status)
    if source_id:
        where.append("a.source_id = ?")
        params.append(int(source_id))
    search_sql, search_params = _search_clause(q)
    if search_sql:
        where.append("EXISTS (SELECT 1 FROM shots s WHERE s.asset_id = a.id" + search_sql + ")")
        params.extend(search_params)
    if usage:
        where.append(
            "EXISTS (SELECT 1 FROM shots s JOIN shot_tags st ON st.shot_id = s.id "
            "JOIN tags t ON t.id = st.tag_id WHERE s.asset_id = a.id AND t.category = 'usage' AND t.name = ?)"
        )
        params.append(usage.strip())
    if tag:
        where.append(
            "EXISTS (SELECT 1 FROM shots s JOIN shot_tags st ON st.shot_id = s.id "
            "JOIN tags t ON t.id = st.tag_id WHERE s.asset_id = a.id AND t.name = ?)"
        )
        params.append(tag.strip().lstrip("#"))
    where_sql = " AND ".join(where)
    conn = connect()
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM assets a WHERE " + where_sql, params
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT a.* FROM assets a WHERE " + where_sql + " ORDER BY "
            "CASE a.status WHEN 'processing' THEN 0 WHEN 'pending' THEN 1 WHEN 'done' THEN 2 ELSE 3 END, "
            "COALESCE(a.analyzed_at, a.updated_at) DESC, a.id DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
        items = [asset_to_card(r) for r in rows]
        # source names (small enough to fetch per call)
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM sources").fetchall()}
        for item in items:
            item["source_name"] = names.get(item["source_id"], "")
        return {"items": items, "total": total, "limit": limit, "offset": offset}
    finally:
        conn.close()


def get_shots(asset_id: int, conn: sqlite3.Connection | None = None) -> list[dict]:
    """Time-ranged records for an asset. Images have one shot at 0..0 for now."""
    own = conn is None
    if own:
        conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM shots WHERE asset_id=? ORDER BY idx, start_ms", (asset_id,)
        ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            try:
                item["analysis"] = json.loads(item.get("analysis_json") or "null")
            except Exception:
                item["analysis"] = None
            item.pop("analysis_json", None)
            out.append(item)
        return out
    finally:
        if own:
            conn.close()


def reset_asset_for_reanalysis(asset_id: int) -> bool:
    conn = connect()
    try:
        cur = conn.execute(
            "UPDATE assets SET status='pending', error=NULL, updated_at=? WHERE id=? AND status!='processing'",
            (now_iso(), asset_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def retry_failed() -> int:
    conn = connect()
    try:
        cur = conn.execute(
            "UPDATE assets SET status='pending', error=NULL, updated_at=? WHERE status='failed'",
            (now_iso(),),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def requeue_all_done() -> int:
    conn = connect()
    try:
        cur = conn.execute(
            "UPDATE assets SET status='pending', updated_at=? WHERE status='done'",
            (now_iso(),),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def reset_processing_to_pending() -> int:
    conn = connect()
    try:
        cur = conn.execute(
            "UPDATE assets SET status='pending', updated_at=? WHERE status='processing'",
            (now_iso(),),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()
