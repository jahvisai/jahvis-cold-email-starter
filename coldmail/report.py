"""Counts for the weekly look, the domain check, and the tagged records for training a local model."""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from datetime import timedelta

from .db import event, get_state, iso, parse
from .drafts import approval_hash
from .config import ConfigError
from .people import company_is_taken, is_blocked
from .stops import held


def report(con, cfg, now) -> str:
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0]
    events = lambda kind: one("SELECT COUNT(*) FROM events WHERE kind=?", kind)
    lines = [
        f"First emails sent: {one('SELECT COUNT(*) FROM drafts WHERE step=1 AND status=?', 'sent')}",
        f"Follow-ups sent: {one('SELECT COUNT(*) FROM drafts WHERE step=2 AND status=?', 'sent')}",
        f"Emails we are not sure went out (never sent again): {one('SELECT COUNT(*) FROM drafts WHERE status=?', 'unknown')}",
        f"People who wrote back: {one('SELECT COUNT(DISTINCT contact_id) FROM inbound WHERE kind=? AND contact_id IS NOT NULL', 'reply')}",
        f"  of those, interested: {one('SELECT COUNT(DISTINCT contact_id) FROM inbound WHERE label=?', 'interested')}",
        f"People who asked to stop: {events('stop')}",
        f"Bounced addresses: {events('bounce_hard')} (sending stops at {cfg['halt']['bounces']})",
        f"Spam complaints: {events('complaint')} (sending stops at {cfg['halt']['complaints']})",
        f"Emails nobody could read (look in the mailbox): {events('unreadable')}",
        f"Bounces or complaints that match nobody we emailed: {events('unmatched_bounce_hard') + events('unmatched_complaint')}",
        f"Emailed after a stop: {events('missed_stop')} (sending stops at {cfg['halt']['missed_stops']})",
        f"Stops from an unknown address, for you to match (run stops): {one('SELECT COUNT(*) FROM stop_review WHERE done_at IS NULL')}",
        f"Stop lists last synced (UTC): {get_state(con, 'stops_synced', 'never')}",
        f"Waiting for your approval: {one('SELECT COUNT(*) FROM drafts WHERE status=?', 'draft')}",
        f"Approved and waiting to go out: {one('SELECT COUNT(*) FROM drafts WHERE status=?', 'approved')}",
        f"Last time every inbox was read (UTC): {get_state(con, 'last_read', 'never')}",
    ]
    if get_state(con, "halt"):
        lines.append("SENDING IS STOPPED: " + get_state(con, "halt"))
    return "\n".join(lines)


ENOUGH = 200  # people emailed before a number says anything


def results(con) -> str:
    """What happened to the people who were emailed, in all and for each pattern. Small numbers are called small."""
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0]
    def group(title, where, *args):
        base = f"FROM drafts d WHERE d.step=1 AND d.status IN ('sent','unknown') AND {where}"
        ids = f"(SELECT d.contact_id {base})"
        sent = one(f"SELECT COUNT(*) {base}", *args)
        event = lambda kind: one(f"SELECT COUNT(DISTINCT contact_id) FROM events WHERE kind=? AND contact_id IN {ids}", kind, *args)
        label = lambda *names: one(f"SELECT COUNT(DISTINCT contact_id) FROM inbound WHERE label IN ({','.join('?' * len(names))}) AND contact_id IN {ids}", *names, *args)
        bounced = event("bounce_hard")
        return (f"{title}: {sent} emailed, {sent - bounced} not bounced, {bounced} bounced, {event('reply')} replied, {label('interested', 'meeting')} interested, "
                f"{label('meeting')} meetings, {event('stop')} stops, {event('complaint')} complaints. " + ("Too few to judge." if sent < ENOUGH else "Enough to compare."))
    out = [group("Everyone", "1=1")]
    for r in con.execute("SELECT DISTINCT pattern FROM drafts WHERE step=1 AND status IN ('sent','unknown') AND pattern IS NOT NULL ORDER BY pattern").fetchall():
        out.append(group(f"Pattern {r['pattern']}", "d.pattern=?", r["pattern"]))
    lists = con.execute("SELECT DISTINCT c.source FROM drafts d JOIN contacts c ON c.id=d.contact_id WHERE d.step=1 AND d.status IN ('sent','unknown') AND c.source IS NOT NULL ORDER BY c.source").fetchall()
    for r in lists if len(lists) > 1 else []:
        out.append(group(f"List {r['source']}", "d.contact_id IN (SELECT id FROM contacts WHERE source=?)", r["source"]))
    held = one("SELECT COUNT(*) FROM contacts WHERE status='holdout'")
    if held:
        out.append(f"Left out on purpose, to compare with: {held} people. Look up by hand how many of them came to you anyway.")
    return "\n".join(out)


def hold_out(con, now, source, percent, rng=None) -> tuple[int, int]:
    """Before anything is sent, picks people by chance who get no email. Once per list, and written down."""
    import random
    if con.execute("SELECT 1 FROM events WHERE kind='holdout' AND detail LIKE ?", (f"%| {source}",)).fetchone():
        raise ConfigError("this list already has a left-out group")
    if con.execute("SELECT 1 FROM contacts c WHERE c.source=? AND (c.status IN ('active','replied','handed to Instantly') OR EXISTS"
                   " (SELECT 1 FROM drafts d WHERE d.contact_id=c.id AND d.status NOT IN ('draft','approved','cancelled','rejected')))", (source,)).fetchone():
        raise ConfigError("someone on this list was already emailed, so the groups would not be fair")
    ids = [r["id"] for r in con.execute("SELECT id FROM contacts WHERE source=? AND status='new' ORDER BY id", (source,))]
    if not ids:
        raise ConfigError("nobody new is on a list with that name yet")
    picked = (rng or random.SystemRandom()).sample(ids, round(len(ids) * percent / 100))
    for cid in picked:
        con.execute("UPDATE contacts SET status='holdout' WHERE id=?", (cid,))
        con.execute("UPDATE drafts SET status='cancelled' WHERE contact_id=? AND status IN ('draft','approved')", (cid,))
        event(con, now, "held_out", cid)
    event(con, now, "holdout", None, f"{len(picked)} of {len(ids)} | {source}")
    return len(picked), len(ids)


def _web_dns(name, kind):
    """For computers without the dig program: ask Google's public DNS page."""
    url = "https://dns.google/resolve?" + urllib.parse.urlencode({"name": name, "type": kind})
    with urllib.request.urlopen(url, timeout=30) as res:
        data = json.load(res)
    if data.get("Status") not in (0, 3):  # 3 means the name does not exist
        raise OSError("the DNS lookup failed")
    want = {"TXT": 16, "MX": 15}[kind]
    return [a["data"].replace('" "', "").strip('"') for a in data.get("Answer", []) if a.get("type") == want]


def _dig(name, kind):
    if not shutil.which("dig"):
        return _web_dns(name, kind)
    done = subprocess.run(["dig", "+short", "+time=5", "+tries=2", kind, name], capture_output=True, text=True, timeout=30)
    if done.returncode:
        return _web_dns(name, kind)
    return [line.replace('" "', "").strip('"') for line in done.stdout.splitlines() if line.strip()]


def check_domain(host: str, selector: str, dig=_dig) -> list[tuple[str, bool, str]]:
    """The four records a sending domain needs. Each row: name, pass or fail, what it means."""
    spf = [t for t in dig(host, "TXT") if t.lower().startswith("v=spf1")]
    dmarc = [t for t in dig("_dmarc." + host, "TXT") if t.lower().startswith("v=dmarc1")]
    dkim = [t for t in dig(f"{selector}._domainkey.{host}", "TXT") if re.search(r"\bp=[A-Za-z0-9+/]{20,}", t)] if selector else []
    return [
        ("MX", bool(dig(host, "MX")), "replies can arrive"),
        ("SPF", len(spf) == 1, "exactly one record says who may send for you"),
        ("DKIM", bool(dkim), "each email is signed"),
        ("DMARC", len(dmarc) == 1, "tells inboxes what to do with fakes"),
    ]


def training_records(con, cfg, private_removed=False):
    """Every part says who wrote it. The training folder decides what may be used. Nothing is relabelled here."""
    me = cfg["owner_tag"]
    who = {"owner": me}
    def record(key, task, parts, by_owner=None):
        return {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"coldmail:{task}:{key}")), "created_at": "", "system": "cold-email", "task": task,
                "parts": parts, "private_removed": private_removed, "verdict": by_owner, "verdict_by": me if by_owner else None}
    for r in con.execute("SELECT * FROM inbound WHERE kind IN ('reply','stop') AND contact_id IS NOT NULL AND label IS NOT NULL"):
        by = me if r["label_by"] == "owner" else "open_model"
        rec = record(f"{r['mailbox']}{r['message_key']}", "reply-sort", [
            {"role": "input", "author": "customer", "detail": "", "text": r["text"]},
            {"role": "label", "author": by, "detail": "" if by == me else r["label_by"], "text": r["label"]}])
        yield {**rec, "created_at": r["at"]}
    for r in con.execute("SELECT * FROM drafts WHERE status IN ('sent','rejected','unknown')"):
        author = who.get(r["author"], r["author"])
        parts = [{"role": "output", "author": author, "detail": "", "text": r["subject"] + "\n\n" + r["body"]}]
        if author != me:  # the owner's own writing stands alone, without text from someone's web page
            parts.insert(0, {"role": "input", "author": "other_tool", "detail": "public web page", "text": r["fact"] or ""})
        rec = record(str(r["message_id"] or r["id"]), "email-write", parts, "no" if r["status"] == "rejected" else "yes")
        yield {**rec, "created_at": r["created_at"]}


def write_training(con, cfg, path: Path, private_removed=False) -> int:
    n = 0
    with open(path, "w", encoding="utf-8") as handle:
        os.chmod(path, 0o600)
        for rec in training_records(con, cfg, private_removed):
            handle.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    return n


def export_instantly(con, cfg, path: Path, now) -> dict:
    """For the version run in Instantly. Same checks as our own sender. Call it only after stops were pulled in."""
    counts = {"written": 0, "with_follow_up": 0, "left_out": 0}
    risky = lambda *texts: any((t or "")[:1] in ("=", "+", "-", "@") for t in texts)  # a spreadsheet would run it as a formula
    as_approved = lambda d: d["status"] == "approved" and approval_hash(con, cfg, d["id"]) == d["approved_hash"]
    if not cfg["stop_sync"]["instantly"]:
        raise ConfigError("Instantly will send too, so set stop_sync.instantly to api or file first")
    rules = cfg.provider_problems("instantly", now.astimezone(cfg.tz).date())
    if rules:
        raise ConfigError("; ".join(rules))
    if Path(path).exists():
        raise ConfigError("that file already exists. Pick a new name, so the last list is not lost")
    with open(path, "x", newline="", encoding="utf-8") as handle:
        os.chmod(path, 0o600)
        writer = csv.writer(handle)
        writer.writerow(["Email", "First Name", "Last Name", "Company Name", "Subject_line", "Email_body", "Follow_up_body"])
        for r in con.execute("SELECT d.*, c.email, c.first_name, c.last_name, c.company, c.check_result, c.checked_at, c.status AS person FROM drafts d"
                             " JOIN contacts c ON c.id=d.contact_id WHERE d.step=1 AND d.status='approved' ORDER BY d.id").fetchall():
            old = not r["checked_at"] or now - parse(r["checked_at"]) > timedelta(days=cfg["verified_max_age_days"])
            second = con.execute("SELECT * FROM drafts WHERE contact_id=? AND step=2 AND status IN ('draft','approved')", (r["contact_id"],)).fetchone()
            if (r["check_result"] != "ok" or old or r["person"] != "new" or held(con, r["contact_id"]) or is_blocked(con, r["email"]) or not as_approved(r)
                    or company_is_taken(con, r["contact_id"], r["email"])
                    or risky(r["first_name"], r["last_name"], r["company"], r["subject"], r["body"], second["body"] if second else "")
                    or (second and not as_approved(second))):  # a follow-up nobody approved would be lost without a word
                counts["left_out"] += 1
                continue
            writer.writerow([r["email"], r["first_name"], r["last_name"], r["company"], r["subject"], r["body"],
                             second["body"] if second else ""])
            # Handed over: this sender must never also email them.
            con.execute("UPDATE drafts SET status='cancelled' WHERE contact_id=? AND status IN ('draft','approved')", (r["contact_id"],))
            con.execute("UPDATE contacts SET status='handed to Instantly' WHERE id=?", (r["contact_id"],))
            con.execute("INSERT INTO events(at,kind,contact_id,detail) VALUES(?,?,?,?)", (iso(now), "handed_over", r["contact_id"], "Instantly"))
            counts["written"] += 1
            counts["with_follow_up"] += bool(second)
    return counts
