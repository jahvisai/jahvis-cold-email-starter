"""Automatic warm-up with real mail: short personal notes to people who said yes, on a schedule, plus a daily blocklist look-up.
No fake chats. Spamhaus lists domains that use services which simulate opens and replies."""
from __future__ import annotations

import csv
import hashlib
import re
import smtplib
import socket
from datetime import date, datetime, timedelta, time
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid

from . import warmup
from .config import EMAIL, PLACEHOLDER, ConfigError, domain_of, norm_email
from .db import event, get_state, halt, iso, parse, set_state
from .people import block, is_blocked
from .quality import PUSHY

PLAN = ((7, 1), (14, 2), (21, 3))  # from this day after started_on: this many notes each weekday, for each mailbox
REST_DAYS = 5     # the same person gets a new note after this many days
MOST_UNANSWERED = 2  # then we leave them alone
WORDS = 120
SPAMHAUS = "dbl.spamhaus.org"


def lookup(name) -> str | None:
    """The blocklist's answer. None means not listed. An error is raised, never read as clean."""
    try:
        return socket.gethostbyname(name)
    except socket.gaierror as exc:
        if exc.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)):
            return None
        raise


def listed(domain, ask=lookup) -> bool | None:
    """True: on the Spamhaus domain list. False: not on it. None: could not find out."""
    real = lambda answer: bool(answer) and answer.startswith("127.0.1.") and not answer.startswith("127.0.1.255")
    try:
        if not real(ask("dbltest.com." + SPAMHAUS)):  # their own test name is always listed, so this proves the look-up works here
            return None
        answer = ask(f"{domain}.{SPAMHAUS}")
    except OSError:
        return None
    return True if real(answer) else False if answer is None else None


def check_lists(con, cfg, now, ask=lookup, again=False) -> list[str]:
    """Once a day. A listed domain stops everything until the owner has looked."""
    today, out = now.astimezone(cfg.tz).date().isoformat(), []
    if not again and get_state(con, "lists_checked") == today:
        return out
    sure = True
    for domain in sorted({domain_of(b["email"]) for b in cfg.mailboxes}):
        found = listed(domain, ask)
        sure = sure and found is False  # a listed domain is looked up again on every run, also after resume
        if found:
            halt(con, now, "a sending domain is on the Spamhaus blocklist")
            out.append(f"{domain} is on the Spamhaus blocklist. Nothing is sent. Look at https://check.spamhaus.org")
        elif found is None:
            out.append(f"{domain}: the blocklist could not be read from this network. Look it up at https://check.spamhaus.org")
        else:
            out.append(f"{domain} is not on the Spamhaus blocklist.")
    if sure:
        set_state(con, "lists_checked", today)
    return out


def add_people(con, path, now) -> dict:
    """A CSV with email, first_name, how_i_know_them and said_yes. Only a yes counts."""
    out = {"added": 0, "no_yes": 0, "left_out": 0}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        rows = csv.DictReader(handle)
        missing = {"email", "first_name", "how_i_know_them", "said_yes"} - set(rows.fieldnames or [])
        if missing:
            raise ConfigError("the file needs these columns: " + ", ".join(sorted(missing)))
        for r in rows:
            address = norm_email(r["email"])
            if (r["said_yes"] or "").strip().lower() not in ("yes", "y"):
                out["no_yes"] += 1
            elif not EMAIL.match(address) or not (r["first_name"] or "").strip() or is_blocked(con, address) or con.execute("SELECT 1 FROM contacts WHERE email=?", (address,)).fetchone():
                out["left_out"] += 1  # a cold contact is never a warm one
            else:
                out["added"] += con.execute("INSERT OR IGNORE INTO friends(email,first_name,known,added_at) VALUES(?,?,?,?)",
                                            (address, r["first_name"].strip(), (r["how_i_know_them"] or "").strip(), iso(now))).rowcount
    return out


def daily(cfg, box, now) -> int:
    today = now.astimezone(cfg.tz).date()
    try:
        age = (today - date.fromisoformat(box["started_on"])).days
    except (KeyError, ValueError, TypeError):
        return 0
    if today.weekday() > 4 or today.isoformat() in cfg["skip_dates"]:
        return 0
    return max((n for start, n in PLAN if age >= start), default=0)


def ready(con, now) -> list:
    """Who may get a note: not in the last days, and not after two notes without an answer."""
    before = iso(now - timedelta(days=REST_DAYS))
    return [r for r in con.execute("SELECT * FROM friends WHERE unanswered<? AND (last_at IS NULL OR last_at<?) ORDER BY COALESCE(last_at,''), id", (MOST_UNANSWERED, before)) if not is_blocked(con, r["email"])
            and not con.execute("SELECT 1 FROM contacts WHERE email=?", (r["email"],)).fetchone()]


def today(con, cfg, now) -> list[dict]:
    """The notes to write today: a person and a mailbox. The same person keeps the same mailbox."""
    if get_state(con, "warm_hold"):
        raise ConfigError("a stop came in from an address we do not know. See who it could be with warm-up list, then run warm-up remove PERSON when it was one of them. Run warm-up remove nobody to go on")
    start = iso(datetime.combine(now.astimezone(cfg.tz).date(), time(0), cfg.tz))
    end = iso(datetime.combine(now.astimezone(cfg.tz).date() + timedelta(days=1), time(0), cfg.tz))
    people, out = ready(con, now), []
    for number, box in enumerate(cfg.mailboxes, 1):
        # Notes share the mailbox's limit with cold email, so they give way once cold email starts.
        sent = con.execute("SELECT COUNT(*) FROM drafts WHERE mailbox=? AND sent_at>=? AND sent_at<?", (box["email"], start, end)).fetchone()[0]
        room = min(daily(cfg, box, now), warmup.cap(con, cfg, box["email"], now) - sent) - warmup.other_mail_today(con, box["email"], start, end)
        for person in [p for p in people if p["mailbox"] in (None, box["email"])][:max(room, 0)]:
            people.remove(person)
            out.append({"person": person["id"], "first_name": person["first_name"], "known": person["known"], "mailbox": number, "notes_before": person["sent"]})
    return out


def check_notes(con, cfg, items, now) -> list[dict]:
    due = {d["person"]: d for d in today(con, cfg, now)}
    if not isinstance(items, list) or not items:
        raise ConfigError("the file must be a list of notes, each with person, subject and body")
    # A file that stopped halfway can be run again: notes that went out are skipped.
    gone = lambda i: con.execute("SELECT 1 FROM friend_notes WHERE friend_id=? AND hash=?", (i.get("person"), digest(" ".join(str(i.get("body") or "").lower().split())))).fetchone()
    items = [i for i in items if not gone(i)]
    if not items:
        raise ConfigError("every note in this file went out already")
    seen, out = set(), []
    for n, item in enumerate(items, 1):
        subject, body, person = str(item.get("subject") or "").strip(), str(item.get("body") or "").strip(), item.get("person")
        if person not in due or person in seen:
            raise ConfigError(f"note {n}: this person is not due today. Run warm-up today")
        if not subject or not body or "\n" in subject or "\r" in subject or len(body.split()) > WORDS or "{" in subject + body or "[" in subject + body:
            raise ConfigError(f"note {n} needs a one-line subject and a body of at most {WORDS} words, with no blanks")
        if PUSHY.search(subject + "\n" + body):
            raise ConfigError(f"note {n} sounds like an advert. A note is a real message to someone you know")
        same = " ".join(body.lower().split())
        if same in {" ".join(o["body"].lower().split()) for o in out} or con.execute("SELECT 1 FROM friend_notes WHERE hash=?", (digest(same),)).fetchone():
            raise ConfigError(f"note {n} is the same as another one. Each person gets their own")
        seen.add(person)
        out.append({**due[person], "subject": subject, "body": body, "hash": digest(same)})
    return out


def digest(text) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def send(con, cfg, items, now, smtp) -> int:
    """Sends notes the owner has read. The caller checks the off switch and reads the inboxes first."""
    from .inbox import check_limits
    if get_state(con, "halt"):
        raise ConfigError("sending is stopped: " + get_state(con, "halt"))
    if get_state(con, "move") == "moved":
        raise ConfigError("Instantly sends from these mailboxes now")
    name = str(cfg.d.get("sender", {}).get("name", "")).strip()
    if not name or PLACEHOLDER.search(name):
        raise ConfigError("your name is not filled in in config.json")
    count = 0
    for note in check_notes(con, cfg, items, now):
        box, person = cfg.mailboxes[note["mailbox"] - 1], con.execute("SELECT * FROM friends WHERE id=?", (note["person"],)).fetchone()
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = formataddr((cfg["sender"]["name"], box["email"])), person["email"], note["subject"]
        msg["Date"], msg["Message-ID"] = format_datetime(now), make_msgid(domain=domain_of(box["email"]))
        msg.set_content(note["body"])
        try:
            client = smtp(box)
        except (OSError, smtplib.SMTPException) as exc:
            raise ConfigError(f"mailbox {note['mailbox']} could not connect ({type(exc).__name__}). {count} notes were sent. Run the same file again later") from exc
        try:
            # Write it down first: if the line drops, nobody gets the same note twice.
            con.execute("UPDATE friends SET last_at=?, sent=sent+1, unanswered=unanswered+1, mailbox=? WHERE id=?", (iso(now), box["email"], person["id"]))
            con.execute("INSERT INTO friend_notes(friend_id,at,hash,message_id) VALUES(?,?,?,?)", (person["id"], iso(now), note["hash"], str(msg["Message-ID"])))
            client.send_message(msg, from_addr=box["email"], to_addrs=[person["email"]])
            warmup.record(con, now, box["email"], "real-mail")
            count += 1
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
            refused = isinstance(exc, smtplib.SMTPRecipientsRefused)
            code = next(iter(exc.recipients.values()))[0] if refused else exc.smtp_code
            if refused and 500 <= code < 600:
                incoming(con, now, box["email"], person, "", "bounce_hard", False, True)
                check_limits(con, cfg, now)
                if get_state(con, "halt"):
                    raise ConfigError("sending is stopped: " + get_state(con, "halt")) from exc
                continue
            # It did not go out, so take the record back and let the same file run again.
            con.execute("DELETE FROM friend_notes WHERE hash=?", (note["hash"],))
            con.execute("UPDATE friends SET last_at=?, sent=?, unanswered=?, mailbox=? WHERE id=?", (person["last_at"], person["sent"], person["unanswered"], person["mailbox"], person["id"]))
            raise ConfigError(f"the mailbox company refused the note to {person['first_name']} (code {code}). {count} notes were sent before it. Run the same file again later") from exc
        except Exception as exc:  # noqa: BLE001 - it may have gone out, so it is never sent again
            warmup.record(con, now, box["email"], "real-mail")
            raise ConfigError(f"we are not sure the note to {person['first_name']} went out ({type(exc).__name__}). Look in the Sent folder. {count} notes were sent before it") from exc
        finally:
            try:
                client.quit()
            except Exception:  # noqa: BLE001 - the note is out already
                pass
    return count


def who(con, mailbox_ids, addresses, everything=""):
    """The warm-up person an email is about: by the note it answers, by address, or by an address inside it."""
    for mid in mailbox_ids:
        row = con.execute("SELECT f.* FROM friends f JOIN friend_notes n ON n.friend_id=f.id WHERE n.message_id=?", (mid,)).fetchone()
        if row:
            return row
    inside = everything.lower()
    for row in con.execute("SELECT * FROM friends WHERE sent>0 ORDER BY id").fetchall():
        if row["email"] in addresses or (inside and re.search(r"(?<![\w.+-])" + re.escape(row["email"]) + r"(?![\w-])", inside)):
            return row
    return None


def incoming(con, now, mailbox, person, sender, kind, stop, readable) -> str:
    """A stop, bounce or complaint ends it for good. Only a real answer counts as one."""
    end = lambda: con.execute("UPDATE friends SET unanswered=99 WHERE id=?", (person["id"],))
    if stop or kind in ("complaint", "bounce_hard", "gone"):
        reason = "asked to stop" if stop else {"complaint": "spam complaint", "bounce_hard": "bounce", "gone": "left the company"}[kind]
        for address in {person["email"], sender if stop else ""} - {""}:
            block(con, now, address, reason)
        end()
        kind = "stop" if stop else kind
        event(con, now, kind, -person["id"])  # below zero: counts toward the limits, and is never mixed up with a cold contact
        return kind
    if kind == "stop" or not readable:  # a bare "no", or an email we could not read: leave them alone, block nobody
        end()
        return "warm no"
    if kind != "reply":  # away, or a delay at the mail company
        return "other"
    con.execute("UPDATE friends SET unanswered=0, answers=answers+1 WHERE id=? AND unanswered<99", (person["id"],))
    if not con.execute("SELECT 1 FROM warmup WHERE mailbox=? AND kind='two-way'", (mailbox,)).fetchone():
        warmup.record(con, now, mailbox, "two-way")
    return "warm answer"


def wrote_from(con, mailbox) -> bool:
    return con.execute("SELECT 1 FROM friends WHERE mailbox=? AND sent>0 LIMIT 1", (mailbox,)).fetchone() is not None


def remove(con, now, value) -> str:
    """The owner says who an unclear stop was from, or takes someone off."""
    if value != "nobody":
        person = con.execute("SELECT * FROM friends WHERE id=? OR email=?", (value, norm_email(value))).fetchone()
        if not person:
            raise ConfigError("that person is not on the warm-up list")
        block(con, now, person["email"], "asked to stop")
        con.execute("UPDATE friends SET unanswered=99 WHERE id=?", (person["id"],))
        more = " A stop is still open. When it was theirs, also run warm-up remove nobody." if get_state(con, "warm_hold") else ""
        return "Saved. That person gets no more email." + more
    set_state(con, "warm_hold", None)
    return "Saved. Notes can go on."


def list_people(con) -> list[str]:
    return [f"person {r['id']}: {r['first_name']}, notes {r['sent']}, answers {r['answers']}" + (", no more notes" if r["unanswered"] >= MOST_UNANSWERED else "") for r in con.execute("SELECT * FROM friends ORDER BY id")]


def summary(con) -> str:
    r = con.execute("SELECT COUNT(*) n, COALESCE(SUM(sent),0) s, COALESCE(SUM(answers),0) a FROM friends").fetchone()
    return f"Warm-up people: {r['n']}. Notes sent: {r['s']}. Answers: {r['a']}."
