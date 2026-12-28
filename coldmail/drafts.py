"""Drafts: checks on the words, and an approval that only counts for the exact text you saw."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .config import norm_email
from .db import event, iso

AUTHORS = {"eli", "owner", "claude", "claude_edited", "open_model", "other_tool", "unknown"}
FAKE_THREAD = re.compile(r"^\s*(re|fw|fwd)\s*:", re.I)
BLANKS = re.compile(r"\{\{|\}\}|\{[a-z_ ]+\}|\[[A-Za-z_ ]+\]")
LINK = re.compile(r"https?://|www\.", re.I)
BANNED = ("i hope this finds you well", "just following up", "circling back", "quick question", "i came across your profile")


class DraftError(Exception):
    pass


def problems(subject: str, body: str, step: int, max_words: int) -> list[str]:
    out = []
    if not subject.strip() or "\n" in subject or "\r" in subject:
        out.append("the subject must be one line")
    if len(subject) > 70:
        out.append("the subject is over 70 letters")
    if step == 1 and FAKE_THREAD.match(subject):
        out.append("a first email may not pretend to be a reply (Re: or Fwd:)")
    if not body.strip():
        out.append("the email is empty")
    if len(body.split()) > max_words:
        out.append(f"the email is over {max_words} words")
    if BLANKS.search(subject + "\n" + body):
        out.append("a blank was not filled in")
    if step == 1 and LINK.search(body):
        out.append("the first email may not hold a link")
    if "\u2014" in subject + body:
        out.append("there is an em dash")
    out += [f'it says "{b}"' for b in BANNED if b in body.lower()]
    return out


def approval_hash(email: str, step: int, subject: str, body: str) -> str:
    return hashlib.sha256(json.dumps([norm_email(email), step, subject, body]).encode()).hexdigest()


def import_drafts(con, path: Path, now, max_words: int) -> dict:
    """A JSON list: email, step (1 or 2), subject, body, author, fact, fact_url."""
    items = json.loads(Path(path).read_text())
    counts = {"added": 0, "skipped": 0, "problems": []}
    for number, item in enumerate(items, 1):
        step = int(item.get("step", 1))
        author = item.get("author", "unknown")
        person = con.execute("SELECT * FROM contacts WHERE email=?", (norm_email(item.get("email")),)).fetchone()
        issues = problems(item.get("subject", ""), item.get("body", ""), step, max_words)
        if author not in AUTHORS:
            issues.append("author must be one of: " + ", ".join(sorted(AUTHORS)))
        if not person:
            issues.append("this person is not on the list")
        elif person["status"] not in ("new", "active"):
            issues.append("this person is " + person["status"])
        if step == 1 and not (item.get("fact") and str(item.get("fact_url", "")).startswith("http")):
            issues.append("a first email needs one true fact and the page it came from")
        if issues:
            counts["problems"].append(f"email {number}: " + "; ".join(issues))
            continue
        done = con.execute(
            "INSERT OR IGNORE INTO drafts(contact_id,step,subject,body,author,fact,fact_url,first_subject,first_body,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (person["id"], step, item["subject"].strip(), item["body"].strip(), author, item.get("fact"), item.get("fact_url"),
             item["subject"].strip(), item["body"].strip(), iso(now))).rowcount
        counts["added" if done else "skipped"] += 1
    return counts


def _get(con, draft_id):
    row = con.execute("SELECT d.*, c.email FROM drafts d JOIN contacts c ON c.id=d.contact_id WHERE d.id=?", (draft_id,)).fetchone()
    if not row:
        raise DraftError("no draft has that number")
    return row


def edit(con, draft_id, subject, body, now, max_words):
    row = _get(con, draft_id)
    if row["status"] not in ("draft", "approved"):
        raise DraftError(f"this email is already {row['status']}")
    subject, body = subject.strip(), body.replace("\r\n", "\n").strip()
    issues = problems(subject, body, row["step"], max_words)
    if issues:
        raise DraftError("; ".join(issues))
    if (subject, body) != (row["subject"], row["body"]):
        author = "claude_edited" if row["author"] == "claude" else row["author"] if row["author"] in ("eli", "owner", "claude_edited") else "unknown"
        con.execute("UPDATE drafts SET subject=?, body=?, author=?, status='draft', approved_hash=NULL, approved_at=NULL WHERE id=?",
                    (subject, body, author, draft_id))


def approve(con, draft_id, now, max_words, seen_hash=None):
    row = _get(con, draft_id)
    if row["status"] != "draft":
        raise DraftError(f"this email is already {row['status']}")
    issues = problems(row["subject"], row["body"], row["step"], max_words)
    if issues:
        raise DraftError("; ".join(issues))
    digest = approval_hash(row["email"], row["step"], row["subject"], row["body"])
    if seen_hash is not None and seen_hash != digest:
        raise DraftError("the text changed after you opened it. Read it again, then approve")
    con.execute("UPDATE drafts SET status='approved', approved_hash=?, approved_at=? WHERE id=?", (digest, iso(now), draft_id))
    event(con, now, "approved", row["contact_id"], f"draft {draft_id}")


def reject(con, draft_id, now):
    row = _get(con, draft_id)
    if row["status"] not in ("draft", "approved"):
        raise DraftError(f"this email is already {row['status']}")
    con.execute("UPDATE drafts SET status='rejected', approved_hash=NULL WHERE id=?", (draft_id,))
    event(con, now, "rejected", row["contact_id"], f"draft {draft_id}")
