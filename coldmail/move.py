"""Moving the same domains and mailboxes to Instantly. One program sends from a mailbox at a time, and passwords never reach a screen or a file."""
from __future__ import annotations

import csv
import json
import os
import re
from datetime import timedelta
from difflib import SequenceMatcher

from . import instantly, warmup
from .config import LOCAL, PLACEHOLDER, ConfigError, secret
from .db import event, get_state, iso, set_state
from .drafts import BLANKS, FAKE_THREAD
from .people import ListError
from .quality import CLAIM, PUSHY

EASY_TOP = 30   # what Instantly itself advises for each mailbox
HARD_TOP = 50   # never more, follow-ups included
MOST_STEPS = 10
MIN_WAIT = 3    # days between two emails of the long sequence


def stage(con) -> str:
    return get_state(con, "move", "here")


def open_follow_ups(con) -> int:
    """People with a first email from here whose follow-up has not gone out. Instantly cannot continue that conversation."""
    return con.execute("SELECT COUNT(*) FROM drafts d JOIN contacts c ON c.id=d.contact_id JOIN drafts f ON f.contact_id=c.id AND f.step=1 AND f.status='sent'"
                       " WHERE d.step=2 AND d.status IN ('draft','approved','sending') AND c.status='active'").fetchone()[0]


def problems(con, cfg, now) -> list[str]:
    out = []
    if not cfg.mailboxes:
        out.append("no mailboxes are set")
    for key in ("name", "company"):
        value = str(cfg.d.get("sender", {}).get(key, "")).strip()
        if not value or PLACEHOLDER.search(value):
            out.append(f"sender.{key} is not filled in")
    for number, box in enumerate(cfg.mailboxes, 1):
        if not os.environ.get(box.get("password_env", "")):
            out.append(f"mailbox {number}: its password variable is not set")
        if any(box[side]["host"] in LOCAL for side in ("smtp", "imap")):
            out.append(f"mailbox {number}: it runs on this computer, so Instantly cannot reach it")
    if not cfg["stop_sync"]["instantly"]:
        out.append("set stop_sync.instantly to api, so every stop goes along")
    return out + cfg.provider_problems("instantly", now.astimezone(cfg.tz).date())


def limits(now_at: int) -> list[int]:
    """The daily limit for each week after the move: up by 5 to 30, then 40 and 50 when all is well."""
    out = [now_at]
    while out[-1] < HARD_TOP:
        out.append(min(out[-1] + 5, EASY_TOP) if out[-1] < EASY_TOP else out[-1] + 10 if out[-1] + 10 <= HARD_TOP else HARD_TOP)
    return out


def show(con, cfg, now) -> list[str]:
    left, at = open_follow_ups(con), stage(con)
    lines = [{"here": "This program sends. The move has not started.", "moving": "Moving: no new first emails from here. Open follow-ups still go out.",
              "moved": "Moved: Instantly sends. This program only reads stops and hands over new people."}[at]]
    if at != "moved":
        lines.append(f"Follow-ups still to send from here: {left}")
    for number, box in enumerate(cfg.mailboxes, 1):
        lines.append(f"Mailbox {number}: daily limit in Instantly, week by week: " + ", ".join(map(str, limits(warmup.cap(con, cfg, box["email"], now)))))
    lines.append(f"Instantly advises {EASY_TOP}. Go above it only after two good weeks: fewer than 2 in 100 bounce, no complaint, and an inbox test of 8 in 10.")
    return lines + ["- " + p for p in problems(con, cfg, now)]


def start(con, now) -> None:
    if stage(con) == "moved":
        raise ConfigError("the move is done already")
    set_state(con, "move", "moving")
    event(con, now, "move_started")


def account(cfg, box, daily) -> dict:
    first, _, last = cfg["sender"]["name"].strip().partition(" ")
    login, key = box.get("login") or box["email"], secret(box["password_env"])
    out = {"email": box["email"], "first_name": first, "last_name": last or cfg["sender"]["company"], "provider_code": 1, "daily_limit": daily,
           "sending_gap": max(int(cfg["min_gap_minutes"]), 10)}
    for side in ("imap", "smtp"):
        out |= {f"{side}_username": login, f"{side}_password": key, f"{side}_host": box[side]["host"], f"{side}_port": int(box[side]["port"])}
    return out


def connect(con, cfg, now, yes=False, call=instantly.call) -> list[str]:
    """Adds each mailbox to Instantly. It starts no campaign and no warm-up. A mailbox that is there already is left as it is."""
    stop = problems(con, cfg, now)
    if stop:
        raise ConfigError("; ".join(stop))
    if yes and stage(con) == "here":
        raise ConfigError("run to-instantly start --yes first")
    if cfg["stop_sync"]["instantly"] != "api":
        raise ConfigError("this needs an Instantly key, so set stop_sync.instantly to api. Without a key, add the mailboxes by hand (see instantly/README.md)")
    there = {str(a.get("email", "")).lower() for a in instantly.pages(lambda after: call(cfg, "GET", "/accounts?limit=100" + (f"&starting_after={after}" if after else "")))}
    lines = []
    for number, box in enumerate(cfg.mailboxes, 1):
        daily = warmup.cap(con, cfg, box["email"], now)
        if box["email"] in there:
            lines.append(f"Mailbox {number}: already in Instantly. Nothing changed. Set its daily campaign limit to {daily} there.")
        elif not yes:
            lines.append(f"Mailbox {number}: would be added, with at most {daily} campaign emails a day.")
        else:
            made = call(cfg, "POST", "/accounts", account(cfg, box, daily), rows=False)
            if str(made.get("email", "")).lower() != box["email"]:
                raise ListError(f"Instantly did not confirm mailbox {number}. Look in Instantly before you try again")
            event(con, now, "mailbox_connected", None, f"mailbox {number}")
            lines.append(f"Mailbox {number}: added, with at most {daily} campaign emails a day. No campaign is running.")
    return lines + ([] if yes else ["Nothing was changed. Add --yes to do it."])


def finish(con, now) -> None:
    if stage(con) != "moving":
        raise ConfigError("run to-instantly start first")
    left = open_follow_ups(con)
    if left:
        raise ConfigError(f"{left} follow-ups still have to go out from here, in the same conversation. Keep running run --send, or skip them on the review page")
    set_state(con, "move", "moved")
    event(con, now, "move_done")


def back(con, now) -> None:
    set_state(con, "move", None)
    event(con, now, "move_undone")


def history(con, path) -> int:
    """Everyone this program has emailed. Upload it as a lead list, so Instantly's check for doubles leaves them out of new campaigns."""
    rows = con.execute("SELECT c.email, c.first_name, c.last_name, c.company, MIN(d.sent_at) a, COUNT(*) n, c.status FROM contacts c JOIN drafts d ON d.contact_id=c.id"
                       " AND d.status IN ('sent','sending','unknown') GROUP BY c.id ORDER BY c.id").fetchall()
    with open(path, "x", newline="", encoding="utf-8") as handle:
        os.chmod(path, 0o600)
        safe = lambda v: "'" + v if (v or "")[:1] in ("=", "+", "-", "@") else v or ""  # a spreadsheet would run it as a formula
        csv.writer(handle).writerows([["Email", "First Name", "Last Name", "Company Name", "First Emailed", "Emails Sent", "Result"],
                                      *[[r["email"], safe(r["first_name"]), safe(r["last_name"]), safe(r["company"]), r["a"][:10], r["n"], r["status"]] for r in rows]])
    return len(rows)


NUDGE = re.compile(r"\b(just (checking|following|circling|bumping)|(checking|circling) (in|back)|bump(ing)? this|quick reminder|(did|have) you (get|got|see|seen|receive|received|read) (a chance to (read|see) )?my (last |first |previous )?(e-?mail|message|note)|any thoughts)\b", re.I)
FAKE_VALUE = re.compile(r"\b((usually|normally|others|customers|clients) (pay|costs?|sells? for)|worth \$?\d|valued at|a? ?gift for you)\b", re.I)
VARIABLE = re.compile(r"\{\{\s*([A-Za-z_]+)\s*\}\}")
KNOWN = {"first_name", "last_name", "company_name", "firstName", "lastName", "companyName"}
URL = re.compile(r"https?://\S+|www\.\S+", re.I)


def check_sequence(steps, personal=2) -> list[str]:
    """The shared follow-ups of a long Instantly sequence, after the two personal emails. Each one must be worth opening."""
    if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) for s in steps):
        raise ConfigError("the file must be a list of emails, each with wait_days, subject, body and gives")
    out, seen = [], []
    if len(steps) + personal > MOST_STEPS:
        out.append(f"that is {len(steps) + personal} emails for one person. {MOST_STEPS} is the most")
    for number, s in enumerate(steps, personal + 1):
        body, subject, gives = (str(s.get(k) or "").strip() for k in ("body", "subject", "gives"))
        say = lambda text: out.append(f"email {number}: {text}")
        wait = s.get("wait_days")
        if type(wait) is not int or wait < MIN_WAIT:
            say(f"wait at least {MIN_WAIT} days")
        if not body:
            say("it is empty")
            continue
        if not gives:
            say("say in gives what the reader gets from it: a tip, an example, a short answer, a free check")
        if "\n" in subject or len(subject) > 70 or FAKE_THREAD.match(subject):
            say("leave the subject empty for the same conversation, or write a short new one without Re:")
        if len(body.split()) > 90:
            say("over 90 words")
        if NUDGE.search(body):
            say("it only asks if they saw the last email. Give them something new")
        if FAKE_VALUE.search(subject + "\n" + body):
            say("it names a price others pay, or calls it a gift. Say what it is")
        if PUSHY.search(subject + "\n" + body):
            say("it has pushy advert words")
        if CLAIM.search(body):
            say("it makes a claim. Keep it only if target.md has the proof")
        if len(URL.findall(body)) > 1:
            say("one link at most")
        unknown = set(VARIABLE.findall(subject + body)) - KNOWN
        if unknown or BLANKS.search(VARIABLE.sub("x", subject + "\n" + body)):
            say("it has a blank that Instantly will not fill in")
        plain = VARIABLE.sub("", body).lower()
        if any(SequenceMatcher(None, plain, old, autojunk=False).ratio() > 0.8 for old in seen):
            say("almost the same as an earlier one")
        seen.append(plain)
    return out
