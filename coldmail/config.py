"""Settings. Keys and passwords are never in the file, only the NAME of an environment variable."""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

LOCAL = {"127.0.0.1", "localhost", "::1"}
EMAIL = re.compile(r"^[a-z0-9_][a-z0-9._%+\-']*@[a-z0-9-]+(\.[a-z0-9-]+)+$")
URL = r"https://[a-z0-9.-]+(/[a-z0-9._/-]*)?"
PLACEHOLDER = re.compile(r"\b(your|example|change[- ]?me|todo)\b|[\[\]{}<>]", re.I)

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


class Config:
    def __init__(self, data: dict, root: Path):
        self.root = Path(root)
        self.d = {**DEFAULTS, **data}
        self.d["halt"] = {**DEFAULTS["halt"], **data.get("halt", {})}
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
        named = [b.get("password_env") for b in self.mailboxes] + [self.d.get("unsubscribe", {}).get(k) for k in ("signing_key_env", "export_key_env")]
        if any(n is not None and not re.fullmatch(r"[A-Z][A-Z0-9_]{2,60}", str(n)) for n in named):
            raise ConfigError("a setting ending in _env must hold the NAME of a variable, like COLDMAIL_BOX_1_PASSWORD, never the password")
        blocked = {d.lower() for d in self.d["never_send_from"]}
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
            try:
                if date.fromisoformat(box["ready_after"]) > today:
                    out.append(f"mailbox {self.mailboxes.index(box) + 1} is still aging until {box['ready_after']}")
            except (KeyError, ValueError):
                out.append(f"mailbox {self.mailboxes.index(box) + 1} needs a ready_after date (YYYY-MM-DD)")
        return out
