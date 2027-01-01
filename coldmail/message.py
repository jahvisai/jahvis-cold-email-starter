"""Builds one plain text email with the footer and the unsubscribe headers."""
from __future__ import annotations

import hashlib
import hmac
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, formataddr, make_msgid

from .config import domain_of, secret


def token(cfg, unsub_id: str) -> str:
    key = secret(cfg["unsubscribe"]["signing_key_env"]).encode()
    return unsub_id + "." + hmac.new(key, unsub_id.encode(), hashlib.sha256).hexdigest()[:32]


def footer(cfg, link: str | None) -> str:
    s = cfg["sender"]
    stop = "Reply stop and I will not email you again."
    if link:
        stop = f"Reply stop, or use this link, and I will not email you again: {link}"
    if s.get("spanish_stop_line"):
        stop += "\nResponda baja y no le escribo m\u00e1s."
    return f"{s['name']}, {s['company']}\n{s['postal_address']}\n{s['ad_notice']}\n{stop}"


def build(cfg, person, draft, box, now, first=None) -> EmailMessage:
    """first is the sent step 1 row when this is the follow-up, so it lands in the same thread."""
    link = None
    if cfg["unsubscribe"]["mode"] == "link":
        link = cfg["unsubscribe"]["url"].rstrip("/") + "/u/" + token(cfg, person["unsub_id"])
    # Long lines allowed: the default setting breaks up a long unsubscribe address, and then inboxes cannot use it.
    msg = EmailMessage(policy=SMTP.clone(max_line_length=900))
    msg["From"] = formataddr((cfg["sender"]["name"], box["email"]))
    msg["To"] = person["email"]
    subject = draft["subject"]
    if first is not None:
        subject = "Re: " + first["subject"]
        msg["In-Reply-To"] = first["message_id"]
        msg["References"] = first["message_id"]
    msg["Subject"] = subject
    msg["Date"] = format_datetime(now)
    msg["Message-ID"] = make_msgid(domain=domain_of(box["email"]))
    mailto = f"<mailto:{box['email']}?subject=stop%20{person['unsub_id']}>"
    if link:
        msg["List-Unsubscribe"] = f"<{link}>, {mailto}"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    else:
        msg["List-Unsubscribe"] = mailto
    msg.set_content(draft["body"].strip() + "\n\n--\n" + footer(cfg, link) + "\n")
    return msg
