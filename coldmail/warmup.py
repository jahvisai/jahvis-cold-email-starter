"""How a new mailbox gets ready, written down and enforced. No fake chats: only mail between real people who expect it."""
from __future__ import annotations

from datetime import date, timedelta

from .db import event, get_state, iso, parse, set_state

SLOW_CAP = 2         # emails a day per mailbox in the week after trouble
LONG_PAUSE_DAYS = 14  # after this many days without sending, the slow start begins again
FIRST_TOTAL = 10     # more than this a day, all mailboxes together, needs the owner's yes
KINDS = ("two-way", "real-mail", "placement", "test-sent")


def record(con, now, mailbox, kind, n=1, total=0):
    con.execute("INSERT INTO warmup(at,mailbox,kind,n,total) VALUES(?,?,?,?,?)", (iso(now), mailbox, kind, n, total))


def step(con, cfg, mailbox, now) -> int:
    """How many times the owner said yes. After a long pause those yeses no longer count."""
    last = con.execute("SELECT MAX(sent_at) t FROM drafts WHERE mailbox=? AND status IN ('sent','sending','unknown')", (mailbox,)).fetchone()["t"]
    if last and (now.astimezone(cfg.tz).date() - parse(last).astimezone(cfg.tz).date()).days > LONG_PAUSE_DAYS and get_state(con, "ramp_step:" + mailbox):
        set_state(con, "ramp_step:" + mailbox, None)
    return int(get_state(con, "ramp_step:" + mailbox, 0))


def sending_age(con, cfg, mailbox, now) -> int:
    """Days since this mailbox began sending cold email. A long pause starts the count again."""
    days = [parse(r["sent_at"]).astimezone(cfg.tz).date() for r in con.execute(
        "SELECT sent_at FROM drafts WHERE mailbox=? AND sent_at IS NOT NULL AND status IN ('sent','sending','unknown') ORDER BY sent_at", (mailbox,))]
    today = now.astimezone(cfg.tz).date()
    start = None
    for before, day in zip([None, *days], days):
        if before is None or (day - before).days > LONG_PAUSE_DAYS:
            start = day
    return 0 if start is None or (today - days[-1]).days > LONG_PAUSE_DAYS else (today - start).days


def slowed(con, now) -> bool:
    """One complaint or three bounces in a week: slow down before the hard stop at 2 and 6."""
    since = iso(now - timedelta(days=7))
    count = lambda kind: con.execute("SELECT COUNT(DISTINCT contact_id) FROM events WHERE kind=? AND at>=?", (kind, since)).fetchone()[0]
    return count("complaint") >= 1 or count("bounce_hard") >= 3


def due_step(con, cfg, mailbox, now) -> int:
    age = sending_age(con, cfg, mailbox, now)
    return max((i for i, (start, _) in enumerate(cfg["ramp"]) if start <= age), default=0)


def cap(con, cfg, mailbox, now) -> int:
    """The limit only goes up when the days have passed AND the owner said yes with raise-limit."""
    limit = cfg["ramp"][min(due_step(con, cfg, mailbox, now), step(con, cfg, mailbox, now))][1]
    return min(limit, SLOW_CAP) if slowed(con, now) else limit


def total(con, cfg) -> int:
    return min(int(cfg["daily_total"]), max(FIRST_TOTAL, int(get_state(con, "total_ok", FIRST_TOTAL))))


def raise_step(con, cfg, mailbox, now) -> int:
    from .config import ConfigError
    have = step(con, cfg, mailbox, now)
    if slowed(con, now) or get_state(con, "halt"):
        raise ConfigError("there was a complaint, or several bounces, so the limit stays where it is")
    if due_step(con, cfg, mailbox, now) <= have:
        raise ConfigError("it is too early for the next step")
    set_state(con, "ramp_step:" + mailbox, have + 1)
    event(con, now, "limit_raised", None, f"step {have + 1}")
    return cfg["ramp"][have + 1][1]


def reset(con, cfg):
    for box in cfg.mailboxes:
        set_state(con, "ramp_step:" + box["email"], None)


def other_mail_today(con, mailbox, start, end) -> int:
    """Inbox tests and real mail use up the same mailbox limit as cold email."""
    return con.execute("SELECT COALESCE(SUM(n),0) FROM warmup WHERE mailbox=? AND kind IN ('real-mail','test-sent') AND at>=? AND at<?",
                       (mailbox, start, end)).fetchone()[0]


def problems(con, cfg, now) -> list[str]:
    import json
    out = []
    test = json.loads(get_state(con, "inbox_test") or "{}")
    for number, box in enumerate(cfg.mailboxes, 1):
        has = lambda sql, *a: con.execute("SELECT 1 FROM warmup WHERE mailbox=? AND " + sql, (box["email"], *a)).fetchone()
        if not has("kind='two-way'"):
            out.append(f"mailbox {number}: write down that you sent a test out and got an answer back (warm-up record two-way)")
        early = has("kind='placement' AND at<?", test["at"]) if test.get("at") else has("kind='placement'")
        if not early:
            out.append(f"mailbox {number}: do one early inbox check in week 2 or 3, before the final test")
    return out


def stages(con, cfg, now) -> list[str]:
    today, out = now.astimezone(cfg.tz).date(), []
    for number, box in enumerate(cfg.mailboxes, 1):
        count = lambda kind: con.execute("SELECT COALESCE(SUM(n),0) FROM warmup WHERE mailbox=? AND kind=?", (box["email"], kind)).fetchone()[0]
        checks = con.execute("SELECT COUNT(*) FROM warmup WHERE mailbox=? AND kind='placement'", (box["email"],)).fetchone()[0]
        try:
            days = (today - date.fromisoformat(box["started_on"])).days
        except (KeyError, ValueError):
            out.append(f"Mailbox {number}: no started_on date yet")
            continue
        sent = con.execute("SELECT COUNT(*) FROM drafts WHERE mailbox=? AND status IN ('sent','unknown')", (box["email"],)).fetchone()[0]
        if sent:
            stage = f"sending, day {sending_age(con, cfg, box['email'], now) + 1}, at most {cap(con, cfg, box['email'], now)} a day"
        elif days < 7:
            stage = "week 1: records, and a test in both directions"
        elif days < 28:
            stage = f"week {days // 7 + 1}: a few real emails to people who expect them, and one early inbox check"
        else:
            stage = "final inbox test, then the slow start"
        out.append(f"Mailbox {number}: {stage}. Real emails noted: {count('real-mail')}. Inbox checks: {checks}.")
    return out
