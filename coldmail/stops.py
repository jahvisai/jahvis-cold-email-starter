"""A stop from an address we never wrote to. We block that address, hold the people it could be about, and ask the owner."""
from __future__ import annotations

import re

from .config import EMAIL, domain_of
from .db import event, iso, set_state
from .notes import wrote_from
from .people import FREE_MAIL, ListError, block

SENT = "SELECT c.*, d.subject AS sent_subject, d.mailbox AS sent_from FROM contacts c JOIN drafts d ON d.contact_id=c.id AND d.step=1 AND d.status IN ('sent','sending','unknown')"


def matches(con, mailbox, subject, everything, sender) -> dict[int, str]:
    """People we wrote to that this could be about, each with the reason. A hint only: it never blocks them."""
    plain = lambda t: re.sub(r"\s+", " ", re.sub(r"(?i)^\s*((re|fw|fwd|rv)\s*:\s*)+", "", t or "")).strip().lower()
    hay, out = " ".join(everything.lower().split()), {}
    for r in con.execute(SENT).fetchall():
        name = f"{r['first_name'] or ''} {r['last_name'] or ''}".strip().lower()
        host = domain_of(r["email"])
        if r["email"] in hay:
            out[r["id"]] = "their address is in the email"
        elif plain(subject) and plain(subject) == plain(r["sent_subject"]) and r["sent_from"] == mailbox:
            out[r["id"]] = "same subject as our email"
        elif host not in FREE_MAIL and domain_of(sender) == host:
            out[r["id"]] = "same company address"
        elif " " in name and len(name) > 6 and name in hay:
            out[r["id"]] = "their name is in the email"
    return out


def queue(con, now, number, mailbox, subject, own, everything, sender) -> None:
    """hold_all: it reads like a short personal stop, but nothing says who we wrote to. Then follow-ups wait for the owner."""
    found = matches(con, mailbox, subject, everything, sender)
    # An advert has its "unsubscribe" and a link in one line. A person has links only in the signature.
    from .inbox import says_no, says_stop
    advert = [line for line in own.splitlines() if says_stop(line) and re.search(r"https?://|www\.", line, re.I)]
    plain = [line for line in own.splitlines() if says_stop(line) and line not in advert]
    answer_like = re.match(r"\s*(re|rv)\s*:", subject or "", re.I) or plain or not advert or says_no(own)
    personal = len(own.split()) <= 60 and bool(answer_like)
    anyone = con.execute(SENT + " WHERE d.mailbox=? LIMIT 1", (mailbox,)).fetchone()
    if not found and personal and wrote_from(con, mailbox):
        set_state(con, "warm_hold", iso(now))  # maybe a warm-up person: no notes until the owner has looked
    if not found and not (personal and anyone):
        return  # nobody was written to from here, or it is an advert that has "unsubscribe" in it
    con.execute("UPDATE inbound SET text=? WHERE id=?", (own[:2000], number))
    con.execute("INSERT INTO stop_review(inbound_id,hold_all) VALUES(?,?)", (number, int(not found)))
    con.executemany("INSERT INTO stop_maybe VALUES(?,?,?)", [(number, cid, why) for cid, why in found.items()])
    event(con, now, "stop_unclear")


def held(con, contact_id, step=1, status="new") -> bool:
    if con.execute("SELECT 1 FROM stop_maybe m JOIN stop_review r ON r.inbound_id=m.inbound_id WHERE r.done_at IS NULL AND m.contact_id=?", (contact_id,)).fetchone():
        return True
    if step == 2 and con.execute("SELECT 1 FROM stop_review r JOIN inbound i ON i.id=r.inbound_id JOIN drafts d ON d.mailbox=i.mailbox AND d.contact_id=? AND d.step=1"
                                 " WHERE r.done_at IS NULL AND r.hold_all=1", (contact_id,)).fetchone():
        return True
    # A coworker of someone in the queue waits too, the same as after a clear stop.
    return con.execute("SELECT 1 FROM stop_maybe m JOIN stop_review r ON r.inbound_id=m.inbound_id JOIN contacts a ON a.id=m.contact_id JOIN contacts b ON b.id=?"
                       " WHERE r.done_at IS NULL AND substr(a.email, instr(a.email,'@')+1)=substr(b.email, instr(b.email,'@')+1)"
                       f" AND substr(a.email, instr(a.email,'@')+1) NOT IN ({','.join('?' * len(FREE_MAIL))})", (contact_id, *sorted(FREE_MAIL))).fetchone() is not None


def waiting(con) -> list[dict]:
    out = []
    for r in con.execute("SELECT i.*, r.hold_all FROM stop_review r JOIN inbound i ON i.id=r.inbound_id WHERE r.done_at IS NULL ORDER BY i.id").fetchall():
        people = con.execute("SELECT c.id, c.first_name, c.last_name, c.company, m.why FROM stop_maybe m JOIN contacts c ON c.id=m.contact_id WHERE m.inbound_id=?", (r["id"],)).fetchall()
        out.append({"id": r["id"], "text": r["text"], "hold_all": bool(r["hold_all"]), "people": [dict(p) for p in people]})
    return out


def answer(con, cfg, now, number, who: str) -> None:
    """The owner says who the stop was from: a person number, an address, or nobody."""
    row = con.execute("SELECT * FROM stop_review WHERE inbound_id=? AND done_at IS NULL", (number,)).fetchone()
    if not row:
        raise ListError("no open stop has that number")
    if who != "nobody":
        value = who.strip().lower()
        person = con.execute("SELECT id, email FROM contacts WHERE " + ("email=?" if EMAIL.match(value) else "id=?"), (value,)).fetchone()
        if not person:
            raise ListError("that person is not on the list")
        if con.execute("SELECT kind FROM inbound WHERE id=?", (number,)).fetchone()["kind"] == "stop":
            block(con, now, person["email"], "asked to stop", cfg=cfg)
        else:  # they answered from another address, so no more follow-ups, the same as any reply
            con.execute("UPDATE contacts SET status='replied' WHERE id=? AND status IN ('new','active')", (person["id"],))
            con.execute("UPDATE drafts SET status='cancelled' WHERE contact_id=? AND status IN ('draft','approved')", (person["id"],))
        con.execute("UPDATE inbound SET contact_id=? WHERE id=?", (person["id"], number))
    con.execute("UPDATE stop_review SET done_at=?, answer=? WHERE inbound_id=?", (iso(now), "nobody" if who == "nobody" else "linked", number))
    event(con, now, "stop_answered")
