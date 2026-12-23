"""
Persist bot sessions to SQLite so they survive gunicorn restarts.

Usage (in app.py startup):
    import session_store
    session_store.init()   # wires hooks + loads existing sessions
"""

import json
import logging
import os
import sqlite3
import threading

log = logging.getLogger(__name__)

DB_PATH = os.getenv("SESSION_DB",
                    os.path.join(os.path.dirname(__file__), "sessions.db"))

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None


def _get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA synchronous=NORMAL")
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                sender_id   TEXT PRIMARY KEY,
                flow        TEXT NOT NULL,
                state       TEXT NOT NULL,
                account_id  TEXT NOT NULL,
                data        TEXT NOT NULL,
                last_update REAL NOT NULL,
                disclosed   INTEGER NOT NULL
            )
        """)
        _conn.commit()
    return _conn


def save_session(session) -> None:
    try:
        with _lock:
            _get_conn().execute("""
                INSERT OR REPLACE INTO sessions
                    (sender_id, flow, state, account_id, data, last_update, disclosed)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                session.sender_id,
                session.flow,
                session.state,
                session.account_id,
                json.dumps(session.data),
                session.last_update,
                int(session.disclosed),
            ))
            _get_conn().commit()
    except Exception as exc:
        log.error("session_store save error: %s", exc)


def delete_session(sender_id: str) -> None:
    try:
        with _lock:
            _get_conn().execute(
                "DELETE FROM sessions WHERE sender_id = ?", (sender_id,)
            )
            _get_conn().commit()
    except Exception as exc:
        log.error("session_store delete error: %s", exc)


def load_all(sessions_dict: dict) -> int:
    """Load persisted sessions into SESSIONS dict. Returns count loaded."""
    import flows  # local import to avoid circular dependency
    try:
        with _lock:
            rows = _get_conn().execute(
                "SELECT sender_id, flow, state, account_id, "
                "data, last_update, disclosed FROM sessions"
            ).fetchall()
        count = 0
        for row in rows:
            sender_id, flow, state, account_id, data_json, last_update, disclosed = row
            s = flows.Session(
                sender_id=sender_id,
                flow=flow,
                state=state,
                account_id=account_id,
                data=json.loads(data_json),
                last_update=last_update,
                disclosed=bool(disclosed),
            )
            sessions_dict[sender_id] = s
            count += 1
        log.info("session_store: loaded %d session(s) from %s", count, DB_PATH)
        return count
    except Exception as exc:
        log.error("session_store load error: %s", exc)
        return 0


def init() -> None:
    """Wire persistence hooks into flows.py and restore sessions from disk."""
    import flows
    flows._save_hook = save_session
    flows._delete_hook = delete_session
    load_all(flows.SESSIONS)
