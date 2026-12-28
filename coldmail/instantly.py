"""Stops in both directions with an Instantly account (API v2). Checked against its docs on 2026-12-28. It never sends an email and never starts a campaign."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from .config import secret
from .people import ListError, read_entry
from .sync import add_blocks, blocked_rows

BASE = "https://api.instantly.ai/api/v2"
PAGES = 1000


def call(cfg, method, path, body=None, rows=True) -> dict:
    req = urllib.request.Request(BASE + path, json.dumps(body).encode() if body is not None else None, method=method, headers={
        "Authorization": "Bearer " + secret(cfg["stop_sync"]["instantly_key_env"]), "Content-Type": "application/json", "User-Agent": "coldmail"})
    from .run import OPENER  # no redirects, so the key goes to Instantly only
    try:
        with OPENER.open(req, timeout=30) as res:
            data = json.load(res)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ListError(f"Instantly could not be read ({getattr(exc, 'code', type(exc).__name__)})") from exc
    if not isinstance(data, dict) or rows and not isinstance(data.get("items"), list):
        raise ListError("Instantly gave a strange answer")
    return data


def pages(ask):
    """Every page, or an error. Half a list is not a list."""
    after, seen = None, set()
    for _ in range(PAGES):
        data = ask(after)
        yield from data["items"]
        after = data.get("next_starting_after")
        if not after:
            return
        if after in seen:
            break
        seen.add(after)
    raise ListError("the list from Instantly did not end")


def pull(cfg, call=call) -> tuple[set, set]:
    """Their block list, and everyone who unsubscribed or bounced there."""
    try:
        listed = {read_entry(i["bl_value"]) for i in pages(lambda after: call(cfg, "GET", "/block-lists-entries?limit=100" + (f"&starting_after={after}" if after else "")))}
        gone = set()
        for name in ("FILTER_VAL_UNSUBSCRIBED", "FILTER_VAL_BOUNCED"):
            for lead in pages(lambda after: call(cfg, "POST", "/leads/list", {"filter": name, "limit": 100, **({"starting_after": after} if after else {})})):
                if lead.get("email"):
                    gone.add(read_entry(lead["email"]))
    except (KeyError, TypeError) as exc:
        raise ListError("Instantly gave a strange answer") from exc
    return listed, gone


def sync(con, cfg, now, call=call) -> None:
    listed, gone = pull(cfg, call)
    add_blocks(con, now, listed | gone, "stopped in Instantly")
    missing = sorted(value for kind, value in blocked_rows(con) - listed)
    for i in range(0, len(missing), 1000):
        part = missing[i:i + 1000]
        done = call(cfg, "POST", "/block-lists-entries/bulk-create", {"bl_values": part})
        if done.get("invalid_count"):
            raise ListError(f"Instantly did not accept {done['invalid_count']} stops. Add them to its block list by hand")
