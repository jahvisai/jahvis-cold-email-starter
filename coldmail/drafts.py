"""Drafts: checks on the words, and an approval that only counts for the exact text you saw."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .config import norm_email
from .message import footer
from .db import event, iso

FOLLOW_UP_WORDS = 59  # "under 60"
FACT_KINDS = {"signal", "standing", "segment"}
MOST_BLANK = 0.25
AUTHORS = {"owner", "claude", "claude_edited", "open_model", "other_tool", "unknown"}
FAKE_THREAD = re.compile(r"^\s*(re|fw|fwd)\s*:", re.I)
BLANKS = re.compile(r"\{\{|\}\}|\{[a-z_ ]+\}|\[[A-Za-z_ ]+\]")
LINK = re.compile(r"https?://|www\.", re.I)
BANNED = ("i hope this finds you well", "just following up", "circling back", "quick question", "i came across your profile")

# An email never volunteers what the owner lacks. Answering honestly when asked is for replies.
NO_PROOF = re.compile(
    r"\b(no|without|lack(ing)?|haven't got|(don't|do not) (yet )?have)\s+((yet|any|a|many|real|public)\s+)*"
    r"(case stud(y|ies)|testimonials?|(customer|client|user) (stories|story|reviews?|results|quotes))\b"
    r"|\b(i|we) (don't|do not) (yet )?have (any )?(customers|clients|users|reviews|results|references)\b"
    r"|\bno (customers|clients|users|results) yet\b"
    r"|\bjust getting (started|(this |it )?off the ground)\b", re.I)


class DraftError(Exception):
    pass


def signs_off(body: str, name: str) -> bool:
    """The sender adds the name under every email, so a name on the last line would show twice."""
    last = body.strip().splitlines()[-1].strip(" ,.-\u2013").lower() if body.strip() else ""
    names = {name.lower(), name.lower().split()[0]} if name.strip() else set()
    return last in names or last in {f"{word}, {n}" for word in ("thanks", "best", "regards", "cheers") for n in names}


def problems(subject: str, body: str, step: int, max_words: int, name: str = "") -> list[str]:
    out = []
    if signs_off(body, name):
        out.append("it ends with your name, and the sender adds your name too. End after the ask")
    if not subject.strip() or "\n" in subject or "\r" in subject:
        out.append("the subject must be one line")
    if len(subject) > 70:
        out.append("the subject is over 70 letters")
    if step == 1 and FAKE_THREAD.match(subject):
        out.append("a first email may not pretend to be a reply (Re: or Fwd:)")
    if not body.strip():
        out.append("the email is empty")
    max_words = min(max_words, FOLLOW_UP_WORDS) if step == 2 else max_words
    if len(body.split()) > max_words:
        out.append(f"the email is over {max_words} words")
    if BLANKS.search(subject + "\n" + body):
        out.append("a blank was not filled in")
    if step == 1 and LINK.search(body):
        out.append("the first email may not hold a link")
    if "\u2014" in subject + body:
        out.append("there is an em dash")
    out += [f'it says "{b}"' for b in BANNED if b in body.lower()]
    if NO_PROOF.search(subject + "\n" + body.replace("\u2019", "'")):
        out.append("it tells the reader what you do not have (customers, results or case studies). Leave that out")
    return out


def final_subject(con, draft) -> str:
    """A follow-up always carries the first email's subject, so it lands in the same thread."""
    if draft["step"] == 1:
        return draft["subject"]
    first = con.execute("SELECT subject FROM drafts WHERE contact_id=? AND step=1", (draft["contact_id"],)).fetchone()
    return "Re: " + first["subject"] if first else ""


def approval_hash(con, cfg, draft_id) -> str:
    """Covers all the reader will see: address, subject, text and footer."""
    row = _get(con, draft_id)
    parts = [row["email"], row["step"], final_subject(con, row), row["body"], footer(cfg, cfg["unsubscribe"].get("url") if cfg["unsubscribe"].get("mode") == "link" else None)]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def import_drafts(con, path: Path, now, max_words: int, name: str = "") -> dict:
    """A JSON list: email, step (1 or 2), subject, body, author, fact, fact_url, fact_kind, pattern. Or email and skip: why nobody wrote to them."""
    items = json.loads(Path(path).read_text())
    counts = {"added": 0, "skipped": 0, "problems": []}
    for number, item in enumerate(items, 1):
        step = int(item.get("step", 1))
        author = item.get("author", "unknown")
        if item.get("skip"):
            who = con.execute("SELECT source FROM contacts WHERE email=?", (norm_email(item.get("email")),)).fetchone()
            if who:
                con.execute("INSERT OR REPLACE INTO blanks VALUES(?,?,?,?)", (who["source"], norm_email(item["email"]), str(item["skip"])[:200], iso(now)))
            else:
                counts["problems"].append(f"email {number}: this person is not on the list")
            continue
        item["body"] = str(item.get("body", "")).replace("\r\n", "\n")
        person = con.execute("SELECT * FROM contacts WHERE email=?", (norm_email(item.get("email")),)).fetchone()
        issues = problems(item.get("subject", ""), item.get("body", ""), step, max_words, name)
        if item.get("fact_kind") and item["fact_kind"] not in FACT_KINDS:
            issues.append("fact_kind must be signal, standing or segment")
        if author not in AUTHORS:
            issues.append("author must be one of: " + ", ".join(sorted(AUTHORS)))
        if not person:
            issues.append("this person is not on the list")
        elif person["status"] not in ("new", "active"):
            issues.append("this person is " + person["status"])
        if step == 1 and not (item.get("fact") and str(item.get("fact_url", "")).startswith("http")):
            issues.append("a first email needs one true fact and the page it came from")
        if step == 2 and person and not con.execute("SELECT 1 FROM drafts WHERE contact_id=? AND step=1", (person["id"],)).fetchone():
            issues.append("a follow-up needs a first email")
        if not issues and step == 2 and norm_subject(item["subject"]) != norm_subject(con.execute("SELECT subject FROM drafts WHERE contact_id=? AND step=1", (person["id"],)).fetchone()["subject"]):
            issues.append("a follow-up repeats the subject of the first email")
        if issues:
            counts["problems"].append(f"email {number}: " + "; ".join(issues))
            continue
        done = con.execute(
            "INSERT OR IGNORE INTO drafts(contact_id,step,subject,body,author,fact,fact_url,first_subject,first_body,created_at,fact_kind,pattern)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (person["id"], step, item["subject"].strip(), item["body"].strip(), author, item.get("fact"), item.get("fact_url"),
             item["subject"].strip(), item["body"].strip(), iso(now), item.get("fact_kind"), str(item.get("pattern") or "")[:60] or None)).rowcount
        con.execute("DELETE FROM blanks WHERE email=?", (person["email"],))
        counts["added" if done else "skipped"] += 1
    return counts


def norm_subject(text) -> str:
    return re.sub(r"(?i)^\s*(re\s*:\s*)+", "", text).strip().lower()


def blank_rates(con) -> list[tuple[str, int, int]]:
    """For each list: its name, how many people were left blank, and how many were looked at."""
    out = []
    for r in con.execute("SELECT source, COUNT(*) n FROM blanks GROUP BY source").fetchall():
        wrote = con.execute("SELECT COUNT(DISTINCT d.contact_id) FROM drafts d JOIN contacts c ON c.id=d.contact_id WHERE c.source=?", (r["source"],)).fetchone()[0]
        out.append((r["source"], r["n"], r["n"] + wrote))
    return out


def too_many_blanks(con) -> list[str]:
    return [f'"{source}": {n} of {all_} people were left blank, which is more than 1 in 4. Look for a second true fact for each one, or use a true fact about their kind of business (fact_kind "segment") with the page it came from'
            for source, n, all_ in blank_rates(con) if n / all_ > MOST_BLANK]


def _get(con, draft_id):
    row = con.execute("SELECT d.*, c.email FROM drafts d JOIN contacts c ON c.id=d.contact_id WHERE d.id=?", (draft_id,)).fetchone()
    if not row:
        raise DraftError("no draft has that number")
    return row


def edit(con, draft_id, subject, body, now, max_words, name=""):
    row = _get(con, draft_id)
    if row["status"] not in ("draft", "approved"):
        raise DraftError(f"this email is already {row['status']}")
    subject, body = subject.strip(), body.replace("\r\n", "\n").strip()
    issues = problems(subject, body, row["step"], max_words, name)
    if issues:
        raise DraftError("; ".join(issues))
    if (subject, body) != (row["subject"], row["body"]):
        author = "claude_edited" if row["author"] == "claude" else row["author"] if row["author"] in ("owner", "claude_edited") else "unknown"
        con.execute("UPDATE drafts SET subject=?, body=?, author=?, status='draft', approved_hash=NULL, approved_at=NULL WHERE id=?",
                    (subject, body, author, draft_id))


def approve(con, cfg, draft_id, now, seen_hash=None):
    row = _get(con, draft_id)
    if row["status"] != "draft":
        raise DraftError(f"this email is already {row['status']}")
    issues = problems(row["subject"], row["body"], row["step"], cfg["max_words"], cfg.get("sender", {}).get("name", ""))
    if issues:
        raise DraftError("; ".join(issues))
    digest = approval_hash(con, cfg, draft_id)
    if seen_hash is not None and seen_hash != digest:
        raise DraftError("the text changed after you opened it. Read it again, then approve")
    con.execute("UPDATE drafts SET status='approved', approved_hash=?, approved_at=? WHERE id=?", (digest, iso(now), draft_id))
    event(con, now, "approved", row["contact_id"], f"draft {draft_id}")


def take_back(con, draft_id, now):
    if con.execute("UPDATE drafts SET status='draft', approved_hash=NULL, approved_at=NULL WHERE id=? AND status='approved'", (draft_id,)).rowcount != 1:
        raise DraftError("it is too late, or it was not approved")
    event(con, now, "taken_back", None, f"draft {draft_id}")


def reject(con, draft_id, now):
    row = _get(con, draft_id)
    if row["status"] not in ("draft", "approved"):
        raise DraftError(f"this email is already {row['status']}")
    con.execute("UPDATE drafts SET status='rejected', approved_hash=NULL WHERE id=?", (draft_id,))
    event(con, now, "rejected", row["contact_id"], f"draft {draft_id}")
