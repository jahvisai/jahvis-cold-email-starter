"""Contacts in, do-not-contact list in and out. A blocked person can never be un-blocked by an import."""
from __future__ import annotations

import csv
import os
import secrets
from datetime import datetime
from pathlib import Path

from .config import EMAIL, domain_of, norm_email
from .db import event, iso

FREE_MAIL = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "aol.com", "icloud.com", "live.com", "msn.com",
             "comcast.net", "bellsouth.net", "att.net", "me.com", "proton.me", "protonmail.com"}
ROLE = {"abuse", "postmaster", "noreply", "no-reply", "webmaster", "hostmaster", "privacy", "legal", "security"}
# Words from the common address checkers, mapped to ok or not ok. Anything else counts as not ok.
CHECK_OK = {"ok", "safe", "valid", "deliverable"}


class ListError(Exception):
    pass


def block(con, now, value, reason, kind="email", cfg=None):
    value = norm_email(value).lstrip("@")
    if not value:
        return
    fresh = con.execute("INSERT OR IGNORE INTO blocked VALUES(?,?,?,?)", (kind, value, reason, iso(now))).rowcount
    where = "email=?" if kind == "email" else "substr(email, instr(email,'@')+1)=?"
    ids = [r["id"] for r in con.execute(f"SELECT id FROM contacts WHERE {where}", (value,))]
    status = "bounced" if reason == "bounce" else "stopped"
    for cid in ids:
        con.execute("UPDATE contacts SET status=? WHERE id=? AND status NOT IN ('stopped')", (status, cid))
        con.execute("UPDATE drafts SET status='cancelled' WHERE contact_id=? AND status IN ('draft','approved')", (cid,))
    if fresh:
        event(con, now, "blocked", ids[0] if ids else None, f"{kind}: {reason}")
        if cfg:
            export_blocked(con, cfg.data_dir / "do-not-contact.csv")


def read_dnc_file(path: Path) -> set[tuple[str, str]]:
    """Read a shared do-not-contact CSV. Every cell that looks like an address or @domain counts."""
    out = set()
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.reader(handle):
            for cell in row:
                value = norm_email(cell)
                if EMAIL.match(value):
                    out.add(("email", value))
                elif value.startswith("@") and "." in value:
                    out.add(("domain", value[1:]))
    return out


def sync_dnc_files(con, cfg, now) -> int:
    """Pull in every shared list. A missing list is an error, so sending stops."""
    count = 0
    for name in cfg["dnc_files"]:
        path = Path(os.path.expanduser(name))
        path = path if path.is_absolute() else cfg.root / path
        try:
            rows = read_dnc_file(path)
        except (OSError, UnicodeDecodeError, csv.Error) as exc:
            raise ListError(f"a shared do-not-contact file could not be read ({type(exc).__name__})") from exc
        for kind, value in rows:
            if not con.execute("SELECT 1 FROM blocked WHERE kind=? AND value=?", (kind, value)).fetchone():
                block(con, now, value, "shared list", kind)
                count += 1
    if count:
        export_blocked(con, cfg.data_dir / "do-not-contact.csv")
    return count


def export_blocked(con, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    with open(temp, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["address_or_domain", "reason", "date_added_utc"])
        for row in con.execute("SELECT * FROM blocked ORDER BY at, value"):
            writer.writerow([("@" if row["kind"] == "domain" else "") + row["value"], row["reason"], row["at"]])
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def is_blocked(con, email: str) -> bool:
    email = norm_email(email)
    host = domain_of(email)
    parts = host.split(".")
    hosts = [".".join(parts[i:]) for i in range(len(parts) - 1)]
    marks = ",".join("?" * len(hosts))
    return con.execute(f"SELECT 1 FROM blocked WHERE (kind='email' AND value=?) OR (kind='domain' AND value IN ({marks}))",
                       (email, *hosts)).fetchone() is not None


def import_contacts(con, path: Path, source: str, now: datetime) -> dict:
    counts = {"added": 0, "already there": 0, "blocked": 0, "bad address": 0}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        fields = {(f or "").strip().lower().replace(" ", "_"): f for f in reader.fieldnames or []}
        if "email" not in fields:
            raise ListError("the list needs a column named email")
        for row in reader:
            pick = lambda key: (row.get(fields.get(key, ""), "") or "").strip()
            email = norm_email(pick("email"))
            if not EMAIL.match(email) or email.split("@")[0] in ROLE:
                counts["bad address"] += 1
                continue
            if is_blocked(con, email):
                counts["blocked"] += 1
                continue
            done = con.execute(
                "INSERT OR IGNORE INTO contacts(email,first_name,last_name,company,title,city,source,source_url,unsub_id,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (email, pick("first_name"), pick("last_name"), pick("company"), pick("title"), pick("city"), source,
                 pick("source_url"), secrets.token_hex(12), iso(now))).rowcount
            counts["added" if done else "already there"] += 1
    return counts


def import_checks(con, path: Path, now: datetime) -> dict:
    """Read the result file of any address checker: one column named email, one named status or result."""
    counts = {"ok": 0, "not ok": 0, "not on the list": 0}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        fields = {(f or "").strip().lower(): f for f in reader.fieldnames or []}
        column = fields.get("status") or fields.get("result")
        if "email" not in fields or not column:
            raise ListError("the check file needs a column named email and one named status or result")
        for row in reader:
            result = "ok" if (row[column] or "").strip().lower() in CHECK_OK else "not ok"
            done = con.execute("UPDATE contacts SET check_result=?, checked_at=? WHERE email=?",
                               (result, iso(now), norm_email(row[fields["email"]]))).rowcount
            counts[result if done else "not on the list"] += 1
    return counts
