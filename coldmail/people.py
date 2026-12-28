"""Contacts in, do-not-contact list in and out. A blocked person can never be un-blocked by an import."""
from __future__ import annotations

import csv
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

from .config import DOMAIN, EMAIL, domain_of, norm_email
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
    if not (EMAIL if kind == "email" else DOMAIN).match(value):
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


def company_is_taken(con, person_id, address) -> bool:
    """True when a coworker is in a conversation, was handed over, or asked us to stop. A coworker who only left does not count."""
    host = domain_of(address)
    return host not in FREE_MAIL and con.execute(
        "SELECT 1 FROM contacts c WHERE id<>? AND substr(email, instr(email,'@')+1)=? AND (status IN ('active','replied','handed to Instantly')"
        " OR (status='stopped' AND NOT EXISTS (SELECT 1 FROM blocked b WHERE b.value=c.email AND b.reason='left the company')))",
        (person_id, host)).fetchone() is not None


def read_entry(value: str) -> tuple[str, str]:
    """An address, or a whole company as @domain or domain. Anything else is an error, never a silent skip."""
    value = norm_email(value)
    inside = re.search(r"<([^<>\s]+)>\s*$", value)
    value = (inside.group(1) if inside else value).replace("mailto:", "", 1)
    if EMAIL.match(value):
        return "email", value
    match = DOMAIN.match(value)
    if not match:
        raise ListError("that is not an email address or a domain")
    if match.group(1) in FREE_MAIL:
        raise ListError(f"{match.group(1)} is a free mail service, so blocking all of it is not allowed. Block one address")
    return "domain", match.group(1)


HEADERS = {"email", "address", "email address", "email_address", "address_or_domain", "domain", "value"}


def read_dnc_file(path: Path) -> set[tuple[str, str]]:
    """Read a do-not-contact file (comma, semicolon or tab). A row that cannot be understood stops everything."""
    with open(path, newline="", encoding="utf-8-sig") as handle:
        text = handle.read()
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ListError("a do-not-contact file is empty")
    mark = max(",;\t", key=lines[0].count)
    rows = [[c.strip() for c in row] for row in csv.reader(lines, delimiter=mark)]
    names = [c.lower() for c in rows[0]]
    columns = [i for i, name in enumerate(names) if name in HEADERS]
    out = set()
    for number, row in enumerate(rows, 1):
        if number == 1 and columns:
            continue
        cells = [row[i] for i in columns if i < len(row)] if columns else row[:1] + [c for c in row[1:] if "@" in c]
        found = set()
        for cell in cells:
            if not cell:
                continue
            try:
                found.add(read_entry(cell))
            except ListError as exc:
                if "free mail" in str(exc) or columns or "@" in cell:
                    raise ListError(f"line {number} of a do-not-contact file: {exc}") from exc
        if not found and (number > 1 or columns):
            raise ListError(f"line {number} of a do-not-contact file has no address or domain")
        out |= found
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
    write_list(path, con.execute("SELECT value, reason, at FROM blocked ORDER BY at, value"))


def write_list(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    with open(temp, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["address_or_domain", "reason", "date_added_utc"])
        writer.writerows(tuple(row) for row in rows)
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
            if con.execute("SELECT 1 FROM friends WHERE email=?", (email,)).fetchone():
                counts["already there"] += 1  # a warm-up person never gets a cold email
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
