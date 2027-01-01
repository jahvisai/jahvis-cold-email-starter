"""Adds the mail records of a sending domain at Cloudflare. It shows the plan first, never deletes, and never touches your main domain."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .config import DOMAIN, ConfigError, protected, secret

BASE = "https://api.cloudflare.com/client/v4"
TOKEN = "CLOUDFLARE_DNS_TOKEN"
TYPES = ("MX", "TXT", "CNAME")


def call(method, path, body=None):
    req = urllib.request.Request(BASE + path, json.dumps(body).encode() if body is not None else None, method=method, headers={
        "Authorization": "Bearer " + secret(TOKEN), "Content-Type": "application/json", "User-Agent": "coldmail"})
    from .run import OPENER
    try:
        with OPENER.open(req, timeout=30) as res:
            data = json.load(res)
    except urllib.error.HTTPError as exc:
        raise ConfigError({401: "Cloudflare did not accept the token", 403: "the Cloudflare token may not edit this domain. Make it with the template Edit zone DNS"}.get(exc.code, f"Cloudflare answered with error {exc.code}")) from exc
    if data.get("success") is not True:
        raise ConfigError("Cloudflare did not do it")
    return data


def full_name(name, domain) -> str:
    name = (name or "@").strip().lower().rstrip(".")
    return domain if name in ("@", domain) else name if name.endswith("." + domain) else f"{name}.{domain}"


def plain(value) -> str:
    """The value the way DNS reads it: long texts come in quoted parts."""
    value = str(value).strip()
    parts = re.findall(r'"((?:[^"\\]|\\.)*)"', value)
    return "".join(parts) if parts and value.startswith('"') else value


def quoted(text) -> str:
    return " ".join('"' + text[i:i + 255] + '"' for i in range(0, len(text), 255))


def wanted(items, domain, report_to="") -> list[dict]:
    """The records from your mailbox company, checked, plus a first DMARC record when it gave none."""
    if not isinstance(items, list) or not items:
        raise ConfigError("the records file must be a list of records")
    out = []
    for n, item in enumerate(items, 1):
        kind, content = str(item.get("type", "")).upper(), plain(item.get("content", ""))
        if kind not in TYPES or not content or re.search(r"[\[\]<>{}]|\byour-(mailbox|sending|main|domain)", content, re.I):
            raise ConfigError(f"record {n} needs a type (MX, TXT or CNAME) and the real value from your mailbox company")
        row = {"type": kind, "name": full_name(item.get("name"), domain), "content": content if kind == "TXT" else content.lower().rstrip(".")}
        if kind == "MX":
            row["priority"] = int(item.get("priority", 10))
        out.append(row)
    for name in {r["name"] for r in out}:
        here = [r for r in out if r["name"] == name]
        if sum(r["type"] == "TXT" and r["content"].lower().startswith("v=spf1") for r in here) > 1:
            raise ConfigError("there are two SPF records for one name in the file. Only one is allowed")
        if len(here) > 1 and any(r["type"] == "CNAME" for r in here):
            raise ConfigError(f"{name} has a CNAME record and another one in the file. They cannot sit next to each other")
    if not any(r["name"] == "_dmarc." + domain for r in out):
        out.append({"type": "TXT", "name": "_dmarc." + domain, "content": "v=DMARC1; p=none" + (f"; rua=mailto:{report_to}" if report_to else "")})
    return out


def same(a, b) -> bool:
    if (a["type"], a["name"]) != (b["type"], b["name"].lower()):
        return False
    if a["type"] == "TXT":
        return a["content"] == plain(b["content"])
    return a["content"] == b["content"].lower().rstrip(".") and (a["type"] != "MX" or a["priority"] == b.get("priority"))


def plan(rows, have, domain) -> tuple[list[dict], list[str]]:
    """What to add, and one line for each record. Anything that would replace or clash stops the whole plan."""
    add, lines, clash = [], [], []
    for row in rows:
        there = [h for h in have if h["name"].lower() == row["name"]]
        if any(same(row, h) for h in there):
            lines.append(f"already there: {row['type']} {row['name']}")
            continue
        start = lambda text: re.match(r"v=(spf1|dmarc1)", text, re.I)
        kind = start(row["content"]) if row["type"] == "TXT" else None
        if kind and any(h["type"] == "TXT" and (m := start(plain(h["content"]))) and m.group(0).lower() == kind.group(0).lower() for h in there):
            clash.append(f"{row['name']} already has another {kind.group(1).upper()} record")
        elif row["type"] == "MX" and any(h["type"] == "MX" and not any(same(w, h) for w in rows) for h in there):
            clash.append(f"{row['name']} already gets mail at another company")
        elif any("CNAME" in (h["type"], row["type"]) for h in there):
            clash.append(f"{row['name']} already has a record that cannot sit next to this one")
        else:
            add.append(row)
            lines.append(f"will add: {row['type']} {row['name']} = {row['content'][:70]}" + (f" (priority {row['priority']})" if "priority" in row else ""))
    if clash:
        raise ConfigError("nothing was changed. " + "; ".join(clash) + ". Look at the records page and decide by hand")
    return add, lines


def zone(domain, call=call) -> str:
    found = [z for z in call("GET", "/zones?" + urllib.parse.urlencode({"name": domain}))["result"] if z["name"].lower() == domain]
    if not found:
        raise ConfigError(f"{domain} is not in this Cloudflare account, or the token cannot see it")
    return found[0]["id"]


def records(zone_id, call=call) -> list[dict]:
    out, page = [], 1
    while True:
        data = call("GET", f"/zones/{zone_id}/dns_records?per_page=100&page={page}")
        out += data["result"]
        if page >= int((data.get("result_info") or {}).get("total_pages") or 1):
            return out
        page += 1


def guard(domain, never) -> str:
    domain = domain.strip().lower().rstrip(".")
    if not DOMAIN.match(domain) or domain.startswith("@"):
        raise ConfigError("that is not a domain")
    if any(domain == d or domain.endswith("." + d) for d in protected(never)):
        raise ConfigError("that domain is on your never_send_from list, so its records are not touched")
    return domain


def setup(domain, items, never=(), report_to="", yes=False, call=call) -> list[str]:
    domain = guard(domain, never)
    rows = wanted(items, domain, report_to)
    zone_id = zone(domain, call)
    add, lines = plan(rows, records(zone_id, call), domain)
    if not yes:
        return lines + ["Nothing was changed. Run it again with --yes to add these."]
    for row in add:
        body = {**row, "ttl": 1, "content": quoted(row["content"]) if row["type"] == "TXT" else row["content"]}
        if row["type"] == "CNAME":
            body["proxied"] = False
        call("POST", f"/zones/{zone_id}/dns_records", body)
    return [line.replace("will add", "added") for line in lines]


def dmarc(domain, policy, never=(), yes=False, call=call) -> list[str]:
    """Moves the DMARC rule from watching (none) to quarantine. Everything else in the record stays."""
    domain = guard(domain, never)
    zone_id = zone(domain, call)
    have = [r for r in records(zone_id, call) if r["type"] == "TXT" and r["name"].lower() == "_dmarc." + domain and plain(r["content"]).lower().startswith("v=dmarc1")]
    if len(have) != 1:
        raise ConfigError(f"there must be exactly one DMARC record, and there are {len(have)}")
    old = plain(have[0]["content"])
    parts = [p.strip() for p in old.split(";") if p.strip() and not re.match(r"(p|pct)\s*=", p.strip(), re.I)]
    new = "; ".join([parts[0], f"p={policy}", *parts[1:]])
    lines = [f"now:  {old}", f"next: {new}"]
    if not yes:
        return lines + ["Nothing was changed. Run it again with --yes to change it."]
    call("PATCH", f"/zones/{zone_id}/dns_records/{have[0]['id']}", {"content": quoted(new)})
    return lines + ["Changed."]
