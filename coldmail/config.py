"""Settings. Keys and passwords are never in the file, only the NAME of an environment variable."""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

LOCAL = {"127.0.0.1", "localhost", "::1"}
EMAIL = re.compile(r"^[a-z0-9_][a-z0-9._%+\-']*@[a-z0-9-]+(\.[a-z0-9-]+)+$")
URL = r"https://[a-z0-9.-]+(/[a-z0-9._/-]*)?"
PLACEHOLDER = re.compile(r"\b(your|example|change[- ]?me|todo)\b|[\[\]{}<>]", re.I)

MIN_DAYS = 30  # days from the domain's first day to the first cold email

DEFAULTS = {
    "live": False,
    "timezone": "America/New_York",
    "window": ["09:00", "16:00"],
    "skip_dates": [],
    "daily_total": 10,
    # [days since the mailbox's first cold email, most cold emails that day]
    "ramp": [[0, 5], [7, 10], [14, 15], [21, 20]],
    "min_gap_minutes": 12,
    "follow_up_business_days": 4,
    "max_words": 120,
    "verified_max_age_days": 30,
    "inbox_test_max_age_days": 30,
    "halt": {"bounces": 6, "complaints": 2, "missed_stops": 1},
    "never_send_from": [],
    "dnc_files": [],
    # Every other tool that sends for you, so one stop counts everywhere. See README, "One stop list".
    "stop_sync": {"only_sender": False, "name": "coldmail", "folder": "", "others": [], "max_age_hours": 24, "instantly": "", "instantly_key_env": "INSTANTLY_API_KEY"},
    "regulated_audience": None,  # true for lending, insurance, health, crypto and the like
    "providers": {},
    "local_model": "",
    "owner_tag": "owner",  # the name export-training writes for your own words
}


class ConfigError(Exception):
    pass


def load_env_file(root: Path) -> None:
    """Reads NAME=value lines from .env in the same folder. A value already set on the computer wins."""
    path = Path(root) / ".env"
    if not path.exists():
        return
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = re.sub(r"^\s*export\s+", "", line).strip()
        if not line or line.startswith("#"):
            continue
        name, eq, value = (part.strip() for part in line.partition("="))
        quoted = re.match(r"""(["'])(.*)\1\s*(#.*)?$""", value)
        value = quoted.group(2) if quoted else re.sub(r"(^|\s+)#.*$", "", value)
        if not eq or not re.fullmatch(r"[A-Z][A-Z0-9_]{2,60}", name):
            print(f"Line {number} of .env was skipped. Write it as NAME=value, with the name in capitals.", file=sys.stderr)
        elif value and not os.environ.get(name):
            os.environ[name] = value


def secret(name: str) -> str:
    value = os.environ.get(name or "", "")
    if not value:
        # Never repeat the name: someone may have pasted the password itself there.
        raise ConfigError("a password or key variable named in config.json is not set")
    return value


def norm_email(value: str) -> str:
    return (value or "").strip().lower()


DOMAIN = re.compile(r"^@?([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z][a-z0-9-]+)$")


def domain_of(email: str) -> str:
    return norm_email(email).rpartition("@")[2]


def protected(value) -> list[str]:
    """The domains that must never send or be changed. A typing mistake here is an error, never an empty list."""
    if not isinstance(value, (list, tuple)):
        raise ConfigError('never_send_from must be a list, like ["your-main-domain.com"]')
    out = []
    for item in value:
        host = re.sub(r"^(https?://)?(www\.)?@?", "", str(item).strip().lower()).split("/")[0].rstrip(".")
        host = host.rpartition("@")[2]
        if not DOMAIN.match(host):
            raise ConfigError("never_send_from holds something that is not a domain")
        out.append(host)
    return out


class Config:
    def __init__(self, data: dict, root: Path):
        self.root = Path(root)
        self.d = {**DEFAULTS, **data}
        self.d["halt"] = {**DEFAULTS["halt"], **data.get("halt", {})}
        extra = set(data.get("stop_sync", {})) - set(DEFAULTS["stop_sync"])
        if extra:
            raise ConfigError(f"unknown setting in stop_sync: {', '.join(sorted(extra))}")
        self.d["stop_sync"] = {**DEFAULTS["stop_sync"], **data.get("stop_sync", {})}
        self.data_dir = self.root / "data"
        self.tz = ZoneInfo(self.d["timezone"])
        self.mailboxes = self.d.get("mailboxes", [])
        self._check()

    def __getitem__(self, key):
        return self.d[key]

    def get(self, key, default=None):
        return self.d.get(key, default)

    @classmethod
    def load(cls, root: Path) -> "Config":
        path = Path(root) / "config.json"
        if not path.exists():
            raise ConfigError("config.json is missing. Copy examples/config.example.json to config.json first.")
        return cls(json.loads(path.read_text()), Path(root))

    def _check(self) -> None:
        if type(self.d["live"]) is not bool:
            raise ConfigError("live must be true or false, without quotes")
        unknown = set(self.d) - set(DEFAULTS) - {"mailboxes", "sender", "unsubscribe", "seed_inboxes"}
        if unknown:
            raise ConfigError(f"unknown setting: {', '.join(sorted(unknown))}")
        seen = set()
        named = [b.get("password_env") for b in self.mailboxes] + [self.d.get("unsubscribe", {}).get(k) for k in ("signing_key_env", "export_key_env")] + [self.d["stop_sync"]["instantly_key_env"] or None]
        if any(n is not None and not re.fullmatch(r"[A-Z][A-Z0-9_]{2,60}", str(n)) for n in named):
            raise ConfigError("a setting ending in _env must hold the NAME of a variable, like COLDMAIL_BOX_1_PASSWORD, never the password")
        blocked = protected(self.d["never_send_from"])
        for box in self.mailboxes:
            email = norm_email(box.get("email"))
            if not EMAIL.match(email) or email in seen:
                raise ConfigError("each mailbox needs its own valid email")
            seen.add(email)
            box["email"] = email
            host = domain_of(email)
            if any(host == d or host.endswith("." + d) for d in blocked):
                raise ConfigError(f"{host} is on your never_send_from list, so no cold email leaves from it")
            for side in ("smtp", "imap"):
                server = box.get(side) or {}
                if not server.get("host") or not server.get("port"):
                    raise ConfigError(f"a mailbox is missing its {side} host or port")
                if server.get("security", "ssl") not in ("ssl", "starttls") and server["host"] not in LOCAL:
                    raise ConfigError("mail logins must use ssl or starttls")
        if not self.d["ramp"] or self.d["ramp"][0][0] != 0 or self.d["ramp"] != sorted(self.d["ramp"]):
            raise ConfigError("ramp must start at day 0 and go up")
        for start, cap in self.d["ramp"]:
            if start < 0 or cap < 0 or cap > 50:
                raise ConfigError("ramp caps must be between 0 and 50 a day per mailbox")
        if not 0 <= int(self.d["daily_total"]) <= 200:
            raise ConfigError("daily_total must be between 0 and 200")

    def live_problems(self, today: date) -> list[str]:
        """Everything in the settings that still blocks real sending."""
        out = []
        if self.d["live"] is not True:
            out.append("live is false in config.json")
        if not self.mailboxes:
            out.append("no mailboxes are set")
        sender = self.d.get("sender", {})
        for key, label in (("name", "your name"), ("company", "your company"), ("postal_address", "your postal address"),
                           ("ad_notice", "the line that says this is a business offer")):
            value = str(sender.get(key, "")).strip()
            if not value or PLACEHOLDER.search(value):
                out.append(f"{label} is not filled in")
        unsub = self.d.get("unsubscribe", {})
        if unsub.get("mode") not in ("link", "reply"):
            out.append("unsubscribe mode must be link or reply")
        if unsub.get("mode") == "link":
            if not re.fullmatch(URL, str(unsub.get("url", "")), re.I):
                out.append("the unsubscribe page needs a real https address")
            for key in ("signing_key_env", "export_key_env"):
                if not os.environ.get(unsub.get(key, "")):
                    out.append(f"{key} names a variable that is not set")
        for box in self.mailboxes:
            if not os.environ.get(box.get("password_env", "")):
                out.append(f"mailbox {self.mailboxes.index(box) + 1}: its password variable is not set")
            number = self.mailboxes.index(box) + 1
            try:
                ready, started = date.fromisoformat(box["ready_after"]), date.fromisoformat(box["started_on"])
                if (ready - started).days < MIN_DAYS:
                    out.append(f"mailbox {number}: ready_after must be at least {MIN_DAYS} days after started_on")
                if max(ready, started + timedelta(days=MIN_DAYS)) > today:
                    out.append(f"mailbox {number} is still aging until {max(ready, started + timedelta(days=MIN_DAYS))}")
            except (KeyError, ValueError, TypeError):
                out.append(f"mailbox {number} needs a started_on and a ready_after date (YYYY-MM-DD)")
        out += self.provider_problems("mailbox", today)
        if self.d["stop_sync"]["instantly"]:
            out += self.provider_problems("instantly", today)
        return out

    def provider_problems(self, which: str, today: date) -> list[str]:
        """The rules page was read, it allows this, and a regulated audience has a yes in writing."""
        label = "your mailbox company" if which == "mailbox" else "Instantly"
        p = self.d["providers"].get(which) or {}
        out = []
        if self.d["regulated_audience"] not in (True, False):
            out.append("say if you write to a regulated field (regulated_audience: true or false)")
        try:
            age = (today - date.fromisoformat(p.get("rules_checked_on", ""))).days
        except (ValueError, TypeError):
            age = None
        if not p.get("name") or not str(p.get("rules_url", "")).startswith("https://") or age is None or not 0 <= age <= 180 or p.get("allows_cold_email") is not True:
            out.append(f"{label}: read its rules on cold email, then fill in providers.{which} (name, rules_url, rules_checked_on, allows_cold_email)")
        if which == "mailbox" and p.get("needs_unsubscribe_link") is True and self.d.get("unsubscribe", {}).get("mode") != "link":
            out.append(f"{label} wants an unsubscribe link in each email, so set up the page in unsubscribe/ and set mode to link")
        if self.d["regulated_audience"] is True:
            try:
                date.fromisoformat(p.get("written_yes_on", ""))
            except (ValueError, TypeError):
                out.append(f"{label}: you write to a regulated field, so get a yes in writing and set written_yes_on")
        return out
