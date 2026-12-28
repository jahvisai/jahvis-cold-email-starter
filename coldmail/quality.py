"""Looks at the whole batch, not one email at a time, and checks the answers you are about to send. It flags. You decide."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

SAME = 0.8         # two lines this alike, without names, count as the same line
MOST = 0.3         # no more than 3 in 10 emails may share a line
LEAST = 3          # and never a flag for fewer than 3
REPLY_WORDS = 80
PARTS = ("subject", "opening", "second line", "closing question")
NEWS = re.compile(r"\b(just (opened|started|launched|moved|hired|joined|bought|posted|won)|recently|congrat\w*|this (week|month)|last week|new(ly)? (opened|launched|hired))\b", re.I)
CLAIM = re.compile(r"\b(\d[\d,.]*\s?(%|percent)|(\d[\d,]*|dozens|hundreds|thousands|many|several) (of )?(happy )?(customers|clients|companies|teams|businesses|users)"
                   r"|guarantee\w*|(our|my) (customers|clients) (say|love|see|get|saw)|case stud(y|ies)|testimonials?|\d+x\b|(doubled|tripled))", re.I)
PUSHY = re.compile(r"\b(act now|limited time|risk[- ]free|special offer|buy now|discount|don't miss|last chance|100% free)\b", re.I)
MAX_SENTENCES = 7  # the greeting does not count
URL = re.compile(r"(?:https?://|www\.)\S+", re.I)


def sentences(text) -> list[str]:
    body = re.sub(r"^\s*(hi|hello|hey|hola|dear)\b[^\n]{0,40}\n", "", text.strip(), flags=re.I)
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", body) if s.strip()]


def shape(text, person) -> str:
    """The line without what belongs to this reader: names, company, city, numbers and words with a capital inside a sentence."""
    for key in ("company", "first_name", "last_name", "city", "title"):
        for word in sorted({person[key] or "", *(person[key] or "").split()}, key=len, reverse=True):
            if len(word) > 2:
                text = re.sub(rf"\b{re.escape(word)}\b('s)?", "_", text, flags=re.I)
    text = re.sub(r"(?<=[a-z,;:_] )[A-Z]\w+", "_", text)
    text = re.sub(r"\d[\d,.]*", "#", text)
    return re.sub(r"(_\s*)+", "_ ", re.sub(r"[^\w#?]+", " ", text.lower())).strip()


def parts_of(draft) -> dict[str, str]:
    lines = sentences(draft["body"])
    asks = [s for s in lines if s.endswith("?")]
    raw = {"subject": draft["subject"] if draft["step"] == 1 else "", "opening": lines[0] if lines else "", "second line": lines[1] if len(lines) > 1 else "",
           "closing question": asks[-1] if asks else ""}
    return {k: shape(v, draft) for k, v in raw.items()}


def alike(a, b) -> bool:
    return len(a) > 3 and len(b) > 3 and SequenceMatcher(None, a.split(), b.split()).ratio() >= SAME


def batch(con) -> list:
    return con.execute("SELECT d.*, c.first_name, c.last_name, c.company, c.city, c.title FROM drafts d JOIN contacts c ON c.id=d.contact_id"
                       " WHERE d.status IN ('draft','approved') ORDER BY d.id").fetchall()


def repeats(rows) -> dict[int, list[str]]:
    """For each email, which of its lines too many others share."""
    out: dict[int, list[str]] = {}
    for step in (1, 2):
        group = [(r["id"], parts_of(r)) for r in rows if r["step"] == step]
        limit = max(LEAST, int(len(group) * MOST) + 1)
        for part in PARTS:
            for number, mine in group:
                like = [other for other, theirs in group if other == number or alike(mine[part], theirs[part])]
                if len(like) >= limit:
                    out.setdefault(number, []).append(f"{len(like)} of {len(group)} emails have almost the same {part}")
    return out


def words(text) -> list[str]:
    return re.findall(r"[a-z0-9\u00e0-\u00ff']+", text.lower().replace("\u2019", "'"))


def echoes(first, second, size=5) -> str | None:
    """Five words in a row from the first email, used again in the follow-up."""
    a = words(first)
    seen = {tuple(a[i:i + size]) for i in range(len(a) - size + 1)}
    b = words(second)
    return next((" ".join(b[i:i + size]) for i in range(len(b) - size + 1) if tuple(b[i:i + size]) in seen), None)


def flags(con) -> dict[int, list[str]]:
    rows = batch(con)
    out = repeats(rows)
    for r in rows:
        mine = out.setdefault(r["id"], [])
        if r["title"] and len(r["title"].split()) >= 5 and r["title"].lower() in r["body"].lower():
            mine.append("a long job title is pasted into a sentence")
        if r["fact_kind"] in ("standing", "segment") and NEWS.search(r["body"]):
            mine.append("the fact has no date, but the email writes about it as news")
        claim = CLAIM.search(r["body"])
        if claim:
            mine.append(f'it claims "{claim.group(0)}". Can you prove it?')
        pushy = PUSHY.search(r["subject"] + "\n" + r["body"])
        if pushy:
            mine.append(f'"{pushy.group(0)}" sounds like an advert')
        if r["step"] == 1 and re.search(r"\bfree\b", r["subject"], re.I):
            mine.append('the subject says "free", which gives the offer away and sounds like an advert')
        if r["step"] == 1 and len(sentences(r["body"])) > MAX_SENTENCES:
            mine.append(f"it has more than {MAX_SENTENCES} sentences. Aim for about 5")
        if r["step"] == 2 and URL.search(r["body"]):
            mine.append("the follow-up has a link. Send links after they answer")
        if r["step"] == 2:
            first = con.execute("SELECT body FROM drafts WHERE contact_id=? AND step=1", (r["contact_id"],)).fetchone()
            again = echoes(first["body"], r["body"]) if first else None
            if again:
                mine.append(f'the follow-up repeats the first email: "{again}"')
    return {k: v for k, v in out.items() if v}


def reply_problems(text, facts="") -> list[str]:
    """Checks one answer before the owner sends it from their own mailbox. The text is never changed, so no link can break here."""
    from .drafts import BANNED, BLANKS, FAKE_THREAD  # noqa: F401
    out = []
    if not text.strip():
        out.append("the answer is empty")
    if len(text.split()) > REPLY_WORDS:
        out.append(f"the answer is over {REPLY_WORDS} words")
    if BLANKS.search(text) or "NEED FACT" in text.upper():
        out.append("a blank was not filled in")
    if "\u2014" in text:
        out.append("there is an em dash")
    out += [f'it says "{b}"' for b in BANNED if b in text.lower()]
    known = " ".join(facts.lower().split())
    honest = re.compile(r"\b(no|not|don't|do not|without)\b[^.?!]*$", re.I)
    for claim in CLAIM.finditer(text):
        if claim.group(0).lower() not in known and not honest.search(text[:claim.start()].replace("\u2019", "'")):
            out.append(f'it claims "{claim.group(0)}", and that is not in target.md')
    for match in URL.finditer(text):
        url = match.group(0)
        clean = url.rstrip(".,;:!?)>\"'")
        host = re.sub(r"(?i)^https?://", "", clean).split("/")[0]
        after = text[match.end():match.end() + 30]
        if not re.fullmatch(r"[\w.-]+\.[a-z]{2,}(:\d+)?", host, re.I) or (url.endswith(".") and re.match(r"\s?[a-z]{2,}(/|\b(?=[/.]))", after)):
            out.append(f"this link looks broken: {url}")
        elif clean.lower() not in known:
            out.append(f"this link is not in target.md: {clean}")
    return out
