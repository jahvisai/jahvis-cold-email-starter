"""One pass: read every inbox, pull in stops, check the limits, then send at most one email per mailbox."""
from __future__ import annotations

import fcntl
import json
import os
import re
import smtplib
import ssl
import urllib.request
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone

from .config import URL, ConfigError, LOCAL, secret
from .db import event, get_state, halt, iso, parse, set_state
from .drafts import approval_hash
from .inbox import check_limits, open_imap, read_mailbox
from .message import build
from .people import ListError, block, company_is_taken, is_blocked
from .stops import held
from . import sync, warmup


class Busy(Exception):
    pass


@contextmanager
def one_at_a_time(cfg):
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    with open(cfg.data_dir / "run.lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Busy("another run is still working") from exc
        yield


def off_switch(cfg) -> bool:
    return (cfg.root / "STOP").exists()


def open_smtp(box):
    server = box["smtp"]
    mode = server.get("security", "ssl")
    context = ssl.create_default_context()
    if mode == "ssl":
        client = smtplib.SMTP_SSL(server["host"], server["port"], timeout=30, context=context)
    else:
        client = smtplib.SMTP(server["host"], server["port"], timeout=30)
        if mode == "starttls":
            client.starttls(context=context)
        elif server["host"] not in LOCAL:
            raise ssl.SSLError("not encrypted")
    if mode != "none":
        client.login(box.get("login") or box["email"], secret(box["password_env"]))
    return client


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect could carry the key to another website


OPENER = urllib.request.build_opener(NoRedirect)


def fetch_unsubs(cfg) -> list[str]:
    u = cfg["unsubscribe"]
    if not re.fullmatch(URL, str(u.get("url", "")), re.I):
        raise ConfigError("the unsubscribe page needs a real https address")
    req = urllib.request.Request(u["url"].rstrip("/") + "/export", headers={"Authorization": "Bearer " + secret(u["export_key_env"]),
                                                                           "User-Agent": "coldmail"})
    with OPENER.open(req, timeout=30) as res:
        data = json.load(res)
    if data.get("ok") is not True or not isinstance(data.get("ids"), list):
        raise ValueError("the unsubscribe page gave a strange answer")
    return [i for i in data["ids"] if isinstance(i, str) and re.fullmatch(r"[0-9a-f]{24}", i)]


def sync_unsubs(con, cfg, now, fetch=fetch_unsubs) -> int:
    # Links in old emails must keep working after a switch to reply mode, so read the page whenever one is set.
    if cfg["unsubscribe"]["mode"] != "link" and not re.fullmatch(URL, str(cfg["unsubscribe"].get("url", "")), re.I):
        return 0
    count = 0
    for uid in fetch(cfg):
        row = con.execute("SELECT email,status FROM contacts WHERE unsub_id=?", (uid,)).fetchone()
        if row and not is_blocked(con, row["email"]):
            block(con, now, row["email"], "used the unsubscribe link", cfg=cfg)
            event(con, now, "stop")
            count += 1
    return count


def local_day(cfg, now) -> tuple[str, str]:
    start = datetime.combine(now.astimezone(cfg.tz).date(), time(0), cfg.tz)
    end = datetime.combine(start.date() + timedelta(days=1), time(0), cfg.tz)
    return iso(start), iso(end)


def in_window(cfg, now) -> bool:
    here = now.astimezone(cfg.tz)
    first, last = (time.fromisoformat(x) for x in cfg["window"])
    return here.weekday() < 5 and here.date().isoformat() not in cfg["skip_dates"] and first <= here.time() < last


def cap_for(con, cfg, box, now) -> int:
    return warmup.cap(con, cfg, box["email"], now)


def sent_today(con, cfg, now, box=None) -> int:
    start, end = local_day(cfg, now)
    sql = "SELECT COUNT(*) n FROM drafts WHERE sent_at>=? AND sent_at<? AND status IN ('sent','sending','unknown')"
    args = [start, end]
    if box:
        sql, args = sql + " AND mailbox=?", args + [box["email"]]
    n = con.execute(sql, args).fetchone()["n"]
    return n + warmup.other_mail_today(con, box["email"], start, end) if box else n


def business_days_between(cfg, then, now) -> int:
    day, end, n = then.astimezone(cfg.tz).date(), now.astimezone(cfg.tz).date(), 0
    while day < end:
        day += timedelta(days=1)
        n += day.weekday() < 5 and day.isoformat() not in cfg["skip_dates"]
    return n


def inbox_test_ok(con, cfg, now) -> bool:
    raw = get_state(con, "inbox_test")
    if not raw:
        return False
    test = json.loads(raw)
    fresh = now - parse(test["at"]) <= timedelta(days=cfg["inbox_test_max_age_days"])
    if not {b["email"] for b in cfg.mailboxes} <= set(test.get("mailboxes", [])):
        return False
    return fresh and test["total"] >= 10 and test["inbox"] / test["total"] >= 0.8


CHANGED = "the text is not the text you approved"


def why_not(con, cfg, draft, person, first, now) -> str | None:
    """Every reason one approved email may not go out right now."""
    if approval_hash(con, cfg, draft["id"]) != draft["approved_hash"]:
        return CHANGED
    if draft["step"] == 1 and get_state(con, "move"):
        return "you are moving to Instantly, so no new people from here. After to-instantly finish, hand them over with export-instantly"
    if is_blocked(con, person["email"]):
        return "on the do-not-contact list"
    if person["status"] != ("new" if draft["step"] == 1 else "active"):
        return "the person is " + person["status"]
    if held(con, person["id"], draft["step"], person["status"]):
        return "a stop came in and we are not sure who it is from. Run stops"
    if person["paused_until"] and parse(person["paused_until"]) > now:
        return "paused (away, or a soft bounce)"
    if person["check_result"] != "ok" or not person["checked_at"]:
        return "the address was not checked"
    if now - parse(person["checked_at"]) > timedelta(days=cfg["verified_max_age_days"]):
        return "the address check is too old"
    if draft["step"] == 2:
        if first is None or first["status"] != "sent":
            return "the first email has not gone out"
        if business_days_between(cfg, parse(first["sent_at"]), now) < cfg["follow_up_business_days"]:
            return "too soon after the first email"
    if draft["step"] == 1 and company_is_taken(con, person["id"], person["email"]):
        return "someone else at this company is already in a conversation, or asked you to stop"
    return None


def next_draft(con, cfg, box, now):
    """Follow-ups go first and only from the mailbox that sent the first email."""
    rows = con.execute("SELECT * FROM drafts WHERE status='approved' ORDER BY step DESC, approved_at, id").fetchall()
    for draft in rows:
        person = con.execute("SELECT * FROM contacts WHERE id=?", (draft["contact_id"],)).fetchone()
        first = None
        if draft["step"] == 2:
            first = con.execute("SELECT * FROM drafts WHERE contact_id=? AND step=1", (draft["contact_id"],)).fetchone()
            if first is None or first["mailbox"] != box["email"]:
                continue
        reason = why_not(con, cfg, draft, person, first, now)
        if reason is None:
            return draft, person, first
        if reason == CHANGED:  # the footer or the first subject changed: show it on the page again
            con.execute("UPDATE drafts SET status='draft', approved_hash=NULL, approved_at=NULL WHERE id=?", (draft["id"],))
    return None


def waiting(con, cfg, now) -> list[str]:
    """Why approved emails are not going out, counted, so "nothing ready" is never a riddle."""
    counts = {}
    for draft in con.execute("SELECT * FROM drafts WHERE status='approved'").fetchall():
        person = con.execute("SELECT * FROM contacts WHERE id=?", (draft["contact_id"],)).fetchone()
        first = con.execute("SELECT * FROM drafts WHERE contact_id=? AND step=1", (draft["contact_id"],)).fetchone() if draft["step"] == 2 else None
        reason = why_not(con, cfg, draft, person, first, now)
        if reason:
            counts[reason] = counts.get(reason, 0) + 1
    return [f"{n} approved, waiting: {reason}" for reason, n in sorted(counts.items())]


def not_sure(con, now, draft, person, detail):
    con.execute("UPDATE drafts SET status='unknown' WHERE id=?", (draft["id"],))
    con.execute("UPDATE contacts SET status='active' WHERE id=? AND status='new'", (person["id"],))
    event(con, now, "unknown", person["id"], detail)
    return "not sure it went out"


def send_one(con, cfg, box, now, smtp=open_smtp) -> str:
    found = next_draft(con, cfg, box, now)
    if not found:
        return "nothing ready"
    draft, person, first = found
    msg = build(cfg, person, draft, box, now, first)
    client = None
    try:
        client = smtp(box)
    except smtplib.SMTPAuthenticationError:
        halt(con, now, "a mailbox login was refused")
        return "login refused"
    except (OSError, smtplib.SMTPException) as exc:
        event(con, now, "connect_failed", None, type(exc).__name__)
        return "could not connect"
    try:
        # Claim it before the network call. A crash after this line leaves 'sending', which is never sent again.
        claimed = con.execute("UPDATE drafts SET status='sending', mailbox=?, message_id=?, sent_at=?, tries=tries+1 WHERE id=? AND status='approved'"
                              " AND approved_hash=?", (box["email"], str(msg["Message-ID"]), iso(now), draft["id"], draft["approved_hash"])).rowcount
        if claimed != 1:
            return "nothing ready"
        try:
            client.send_message(msg, from_addr=box["email"], to_addrs=[person["email"]])
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
            code = next(iter(exc.recipients.values()))[0] if isinstance(exc, smtplib.SMTPRecipientsRefused) else exc.smtp_code
            if isinstance(exc, smtplib.SMTPRecipientsRefused) and 500 <= code < 600:
                con.execute("UPDATE drafts SET status='failed' WHERE id=?", (draft["id"],))
                block(con, now, person["email"], "bounce", cfg=cfg)
                event(con, now, "bounce_hard", person["id"], str(code))
                check_limits(con, cfg, now)
                return "address refused"
            if 500 <= code < 600:
                con.execute("UPDATE drafts SET status='failed' WHERE id=?", (draft["id"],))
                halt(con, now, f"the mailbox company refused an email (code {code})")
                return "refused by the mailbox company"
            if not 400 <= code < 500:  # a strange answer: the email may have been accepted, so never send it again
                return not_sure(con, now, draft, person, f"code {code}")
            status = "approved" if draft["tries"] < 2 else "failed"
            con.execute("UPDATE drafts SET status=?, mailbox=CASE WHEN step=2 THEN mailbox END, message_id=NULL, sent_at=NULL WHERE id=?", (status, draft["id"]))
            event(con, now, "try_later", person["id"], str(code))
            return "try later"
        except Exception as exc:  # noqa: BLE001 - it may or may not have gone out, so never send it again
            return not_sure(con, now, draft, person, type(exc).__name__)
    finally:
        try:
            client.quit()
        except Exception:  # noqa: BLE001
            pass
    con.execute("UPDATE drafts SET status='sent' WHERE id=?", (draft["id"],))
    con.execute("UPDATE contacts SET status='active' WHERE id=? AND status='new'", (person["id"],))
    event(con, now, "sent", person["id"], f"step {draft['step']}")
    return "sent"


def recover(con, cfg, now):
    """A run that died in the middle leaves 'sending'. Mark it unknown. Also catch any email sent after a stop."""
    for row in con.execute("SELECT * FROM drafts WHERE status='sending'").fetchall():
        con.execute("UPDATE drafts SET status='unknown' WHERE id=?", (row["id"],))
        con.execute("UPDATE contacts SET status='active' WHERE id=? AND status='new'", (row["contact_id"],))
        event(con, now, "unknown", row["contact_id"], "a run stopped halfway")
    missed = con.execute(
        "SELECT d.id, d.contact_id FROM drafts d JOIN contacts c ON c.id=d.contact_id JOIN blocked b ON (b.kind='email' AND b.value=c.email)"
        " OR (b.kind='domain' AND (substr(c.email, instr(c.email,'@')+1)=b.value OR c.email LIKE '%.'||b.value))"
        " WHERE d.status IN ('sent','unknown') AND d.sent_at > b.at AND NOT EXISTS"
        " (SELECT 1 FROM events e WHERE e.kind='missed_stop' AND e.detail='draft '||d.id)").fetchall()
    for row in missed:
        event(con, now, "missed_stop", row["contact_id"], f"draft {row['id']}")
    check_limits(con, cfg, now)


def alert(cfg, text):
    """Optional: posts one line with no names or addresses to a chat webhook."""
    url = os.environ.get("COLDMAIL_ALERT_WEBHOOK", "")
    if url.startswith("https://"):
        req = urllib.request.Request(url, json.dumps({"text": "Cold email: " + text}).encode(), {"Content-Type": "application/json"})
        try:
            OPENER.open(req, timeout=10).close()
        except OSError:
            pass


def pull_stops(con, cfg, now, imap=open_imap, fetch=fetch_unsubs, instantly=None):
    """Every stop we can know about, before people are handed to another sender. Any failure raises, and nothing is handed over."""
    problem = sync.config_problem(cfg)
    if problem:
        raise ConfigError(problem)
    used = {r["mailbox"] for r in con.execute("SELECT DISTINCT mailbox FROM drafts WHERE mailbox IS NOT NULL")}
    try:
        for box in cfg.mailboxes:
            if box["email"] in used:  # a mailbox that never sent has no replies to read
                read_mailbox(con, cfg, box, now, imap)
                if box.get("no_spam_folder") is not True and not get_state(con, "spam_folder:" + box["email"]):
                    raise ConfigError("the spam folder of a mailbox was not found, so a stop could be missed. Add it to spam_folders")
        sync_unsubs(con, cfg, now, fetch)
        sync.sync_all(con, cfg, now, instantly)
    except (ListError, ConfigError):
        raise
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(f"stops could not be read ({type(exc).__name__}), so nobody was handed over") from exc


def read_all(con, cfg, now, imap=open_imap, instantly=None):
    """Every inbox and every stop list, or an error. Used before warm-up notes go out."""
    problem = sync.config_problem(cfg)
    if problem:
        raise ConfigError(problem)
    try:
        for number, box in enumerate(cfg.mailboxes, 1):
            read_mailbox(con, cfg, box, now, imap)
            if box.get("no_spam_folder") is not True and not get_state(con, "spam_folder:" + box["email"]):
                raise ConfigError(f"the spam folder of mailbox {number} was not found, so a stop could be missed. Add it to spam_folders")
        sync.sync_all(con, cfg, now, instantly)
    except (ListError, ConfigError):
        raise
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(f"an inbox or stop list could not be read ({type(exc).__name__}), so nothing was sent") from exc


def run_once(con, cfg, now=None, send=False, imap=open_imap, smtp=open_smtp, fetch=fetch_unsubs, instantly=None) -> dict:
    """send=False reads and reports only. Real email needs send=True AND every check below."""
    clock = (lambda: now) if isinstance(now, datetime) else now or (lambda: datetime.now(timezone.utc))
    now = clock()
    out = {"read": {}, "sent": 0, "why": []}
    recover(con, cfg, now)
    broken = lambda: con.execute("SELECT COUNT(*) FROM events WHERE kind='unreadable'").fetchone()[0]
    before = broken()
    try:
        # Reading always comes first, even when sending is off, so a stop is never late.
        for i, box in enumerate(cfg.mailboxes, 1):
            for kind, n in read_mailbox(con, cfg, box, now, imap).items():
                out["read"][kind] = out["read"].get(kind, 0) + n
        sync_unsubs(con, cfg, now, fetch)
        sync.sync_all(con, cfg, now, instantly)
        set_state(con, "last_read", iso(now))
        set_state(con, "read_failed", None)
    except Exception as exc:  # noqa: BLE001 - any failure here means we may have missed a stop, so nothing is sent
        name = str(exc) if isinstance(exc, (ListError, ConfigError)) else type(exc).__name__
        event(con, now, "read_failed", None, name)
        if not get_state(con, "read_failed"):
            alert(cfg, "replies could not be read, so nothing is being sent")
        set_state(con, "read_failed", iso(now))
        out["why"].append(f"replies could not be read ({name}), so nothing was sent")
        return out
    if broken() > before:
        alert(cfg, "an email could not be read. Open the mailbox and look at it yourself")
        out["unreadable"] = broken() - before
    began = now
    now = clock()  # reading can be slow, or the computer slept, so look at the time again
    out["why"] = blockers(con, cfg, now)
    if not send:
        out["why"].insert(0, "this was a practice run")
    if out["why"]:
        return out
    for box in cfg.mailboxes:
        now = clock()
        if off_switch(cfg) or get_state(con, "halt") or not in_window(cfg, now):
            break
        if now - began > timedelta(minutes=10):
            out["why"].append("reading was more than 10 minutes ago, so the next run reads again first")
            break
        if sent_today(con, cfg, now) >= warmup.total(con, cfg):
            out["why"].append("today's total is reached")
            break
        if sent_today(con, cfg, now, box) >= cap_for(con, cfg, box, now):
            out["why"].append("a mailbox reached its limit for today")
            continue
        last = con.execute("SELECT MAX(sent_at) s FROM drafts WHERE mailbox=?", (box["email"],)).fetchone()["s"]
        if last and now - parse(last) < timedelta(minutes=cfg["min_gap_minutes"]):
            out["why"].append("a mailbox sent one a few minutes ago")
            continue
        try:  # once more, right before the email: another tool may have taken a stop a minute ago
            sync_unsubs(con, cfg, now, fetch)
            sync.sync_all(con, cfg, now, instantly)
        except Exception as exc:  # noqa: BLE001
            event(con, now, "read_failed", None, type(exc).__name__)
            out["why"].append(f"the stop lists could not be read ({exc if isinstance(exc, (ListError, ConfigError)) else type(exc).__name__}), so nothing more was sent")
            break
        result = send_one(con, cfg, box, now, smtp)
        if result == "sent":
            out["sent"] += 1
        else:
            out["why"].append(result)
    if "nothing ready" in out["why"]:
        out["why"] += waiting(con, cfg, now)
    if get_state(con, "halt"):
        alert(cfg, "sending is stopped: " + get_state(con, "halt"))
    return out


def blockers(con, cfg, now) -> list[str]:
    out = cfg.live_problems(now.astimezone(cfg.tz).date())
    if off_switch(cfg):
        out.append("the off switch is on (a file named STOP)")
    if get_state(con, "halt"):
        out.append("sending is stopped: " + get_state(con, "halt"))
    if get_state(con, "move") == "moved":
        out.append("Instantly sends from these mailboxes now")
    if not inbox_test_ok(con, cfg, now):
        out.append("the inbox test has not passed (8 of 10 in the inbox) for every mailbox in the last month")
    out += sync.problems(con, cfg, now) + warmup.problems(con, cfg, now)
    for number, box in enumerate(cfg.mailboxes, 1):
        if box.get("no_spam_folder") is not True and not get_state(con, "spam_folder:" + box["email"]):
            out.append(f"mailbox {number}: its spam folder was not found yet. Do a practice run, or add the folder to spam_folders")
    if not in_window(cfg, now):
        out.append("it is outside your sending hours")
    return out
