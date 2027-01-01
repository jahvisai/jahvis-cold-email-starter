"""One local SQLite file holds the contacts, drafts, replies and the do-not-contact list."""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts(
  id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, first_name TEXT, last_name TEXT, company TEXT, title TEXT,
  city TEXT, source TEXT NOT NULL, source_url TEXT, check_result TEXT, checked_at TEXT,
  status TEXT NOT NULL DEFAULT 'new', paused_until TEXT, unsub_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS drafts(
  id INTEGER PRIMARY KEY, contact_id INTEGER NOT NULL REFERENCES contacts(id), step INTEGER NOT NULL CHECK(step IN (1,2)),
  subject TEXT NOT NULL, body TEXT NOT NULL, author TEXT NOT NULL, fact TEXT, fact_url TEXT,
  first_subject TEXT NOT NULL, first_body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft', approved_hash TEXT, approved_at TEXT, tries INTEGER NOT NULL DEFAULT 0,
  mailbox TEXT, message_id TEXT UNIQUE, sent_at TEXT, created_at TEXT NOT NULL, UNIQUE(contact_id, step));
CREATE TABLE IF NOT EXISTS blocked(
  kind TEXT NOT NULL CHECK(kind IN ('email','domain')), value TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL,
  PRIMARY KEY(kind, value));
CREATE TABLE IF NOT EXISTS inbound(
  id INTEGER PRIMARY KEY, mailbox TEXT NOT NULL, message_key TEXT NOT NULL, contact_id INTEGER, kind TEXT NOT NULL,
  at TEXT NOT NULL, text TEXT, label TEXT, label_by TEXT, UNIQUE(mailbox, message_key));
CREATE TABLE IF NOT EXISTS folders(
  mailbox TEXT, folder TEXT, uidvalidity TEXT, last_uid INTEGER, PRIMARY KEY(mailbox, folder));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, contact_id INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS warmup(id INTEGER PRIMARY KEY, at TEXT NOT NULL, mailbox TEXT NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL, total INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS friends(
  id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, first_name TEXT NOT NULL, known TEXT, added_at TEXT NOT NULL, mailbox TEXT,
  last_at TEXT, sent INTEGER NOT NULL DEFAULT 0, unanswered INTEGER NOT NULL DEFAULT 0, answers INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS friend_notes(friend_id INTEGER NOT NULL, at TEXT NOT NULL, hash TEXT NOT NULL UNIQUE, message_id TEXT);
CREATE TABLE IF NOT EXISTS stop_review(
  inbound_id INTEGER PRIMARY KEY REFERENCES inbound(id), hold_all INTEGER NOT NULL, done_at TEXT, answer TEXT);
CREATE TABLE IF NOT EXISTS stop_maybe(inbound_id INTEGER NOT NULL, contact_id INTEGER NOT NULL, why TEXT NOT NULL, PRIMARY KEY(inbound_id, contact_id));
CREATE TABLE IF NOT EXISTS blanks(source TEXT NOT NULL, email TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(source, email));
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
"""


def iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def connect(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)
    path = data_dir / "coldmail.db"
    con = sqlite3.connect(path, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    have = {r["name"] for r in con.execute("PRAGMA table_info(drafts)")}
    for column in ("fact_kind", "pattern"):  # files made by an older version
        if column not in have:
            con.execute(f"ALTER TABLE drafts ADD COLUMN {column} TEXT")
    os.chmod(path, 0o600)
    return con


def event(con, now, kind, contact_id=None, detail=""):
    con.execute("INSERT INTO events(at,kind,contact_id,detail) VALUES(?,?,?,?)", (iso(now), kind, contact_id, detail))


def get_state(con, key, default=None):
    row = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(con, key, value):
    if value is None:
        con.execute("DELETE FROM state WHERE key=?", (key,))
    else:
        con.execute("INSERT INTO state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def halt(con, now, reason):
    """Stop all sending until a person runs resume. The first reason is kept."""
    if not get_state(con, "halt"):
        set_state(con, "halt", reason)
        event(con, now, "halt", None, reason)
