"""Durable session observations and the current catalog projection."""

import hashlib
import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    host_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    checked_at REAL NOT NULL,
    last_success_at REAL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS session_events (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(id),
    chat_id TEXT NOT NULL,
    observed_at REAL NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_event_history ON session_events(source_id, chat_id, observed_at);
CREATE TABLE IF NOT EXISTS session_catalog (
    source_id TEXT NOT NULL REFERENCES sources(id),
    chat_id TEXT NOT NULL,
    event_id TEXT NOT NULL REFERENCES session_events(id),
    visible INTEGER NOT NULL CHECK (visible IN (0, 1)),
    PRIMARY KEY (source_id, chat_id)
);
CREATE TABLE IF NOT EXISTS host_status (
    host_id TEXT PRIMARY KEY,
    observed_at REAL NOT NULL,
    payload TEXT NOT NULL
);
"""


def open_store(path):
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        pass
    db = sqlite3.connect(path, timeout=5)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        return db
    except sqlite3.Error:
        db.close()
        raise


def open_reader(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def record_poll(db, source_id, host_id, project_id, observed_at, chats=None, error=None):
    if (chats is None) == (error is None):
        raise ValueError("a poll needs a catalog or an error")
    with db:
        db.execute("BEGIN IMMEDIATE")
        source = db.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        if source and (source["host_id"], source["project_id"]) != (host_id, project_id):
            raise ValueError("source_id is already registered for another host or project")
        if source and source["checked_at"] >= observed_at:
            return 0
        success = observed_at if error is None else None
        db.execute("""INSERT INTO sources VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                      checked_at=excluded.checked_at,error=excluded.error,
                      last_success_at=coalesce(excluded.last_success_at,sources.last_success_at)""",
                   (source_id, host_id, project_id, observed_at, success, error))
        if error is not None:
            return 0
        db.execute("UPDATE session_catalog SET visible=0 WHERE source_id=? AND visible=1", (source_id,))
        inserted = 0
        for chat_id, chat in chats.items():
            payload = json.dumps(chat, sort_keys=True, separators=(",", ":"))
            event_id = hashlib.sha256(json.dumps([source_id, chat_id, payload]).encode()).hexdigest()
            inserted += db.execute("INSERT OR IGNORE INTO session_events VALUES (?,?,?,?,?)",
                                   (event_id, source_id, chat_id, observed_at, payload)).rowcount
            db.execute("""INSERT INTO session_catalog VALUES (?,?,?,1) ON CONFLICT(source_id,chat_id)
                          DO UPDATE SET event_id=excluded.event_id,visible=1""", (source_id, chat_id, event_id))
        return inserted


def current_status(db, now, stale_after):
    sources = []
    for row in db.execute("SELECT * FROM sources ORDER BY id"):
        source = dict(row)
        if source["error"] is not None:
            availability = "unavailable"
        elif now - source["checked_at"] > stale_after:
            availability = "stale"
        else:
            availability = "available"
        sources.append({**source, "availability": availability})
    chats = [{"source_id": row["source_id"], **json.loads(row["payload"])} for row in db.execute("""
        SELECT c.source_id,e.payload FROM session_catalog c JOIN session_events e ON e.id=c.event_id
        WHERE c.visible=1 ORDER BY c.source_id,c.chat_id""")]
    hosts = [{"host_id": row["host_id"], "observed_at": row["observed_at"],
              "stale": now - row["observed_at"] > stale_after, **json.loads(row["payload"])}
             for row in db.execute("SELECT * FROM host_status ORDER BY host_id")]
    return {"sources": sources, "chats": chats, "hosts": hosts}


def record_host(db, host_id, observed_at, payload):
    with db:
        db.execute("""INSERT INTO host_status VALUES (?,?,?) ON CONFLICT(host_id) DO UPDATE
                      SET observed_at=excluded.observed_at,payload=excluded.payload
                      WHERE excluded.observed_at>host_status.observed_at""",
                   (host_id, observed_at, json.dumps(payload, allow_nan=False)))


def session_history(db, source_id, chat_id, *, limit=-1):
    rows = db.execute("""SELECT id,observed_at,payload FROM session_events WHERE source_id=? AND chat_id=?
                         ORDER BY observed_at DESC,id DESC LIMIT ?""", (source_id, chat_id, limit)).fetchall()
    return [{"event_id": row["id"], "observed_at": row["observed_at"], **json.loads(row["payload"])}
            for row in reversed(rows)]
