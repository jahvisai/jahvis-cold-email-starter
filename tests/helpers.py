import json
import os
import smtplib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from coldmail import db, drafts, people, run, warmup
from coldmail.config import Config

NOW = datetime(2027, 2, 9, 15, 0, tzinfo=timezone.utc)  # a Tuesday, 10 in the morning in New York
BODY = "Hi Pat,\n\nYour team page says you opened a second office in Doral. Who picks up new leads when both are out?\n\nWant the checklist?"


RULES = {"name": "Made Up Mail", "rules_url": "https://mail.test/rules", "rules_checked_on": "2027-01-05", "allows_cold_email": True}


def settings(**more):
    base = {
        "live": True, "min_gap_minutes": 0, "follow_up_business_days": 4,
        "sender": {"name": "Sam Lee", "company": "Lee Co", "postal_address": "1 Main St, Miami, FL 33101", "ad_notice": "This is a business offer from Lee Co."},
        "unsubscribe": {"mode": "link", "url": "https://stop.test", "signing_key_env": "T_SIGN", "export_key_env": "T_EXPORT"},
        "never_send_from": ["main.test"], "regulated_audience": False, "stop_sync": {"only_sender": True},
        "providers": {"mailbox": RULES, "instantly": RULES},
        "mailboxes": [{"email": "sam@send.test", "password_env": "T_PASS", "started_on": "2026-12-30", "ready_after": "2027-02-01",
                       "smtp": {"host": "smtp.send.test", "port": 465}, "imap": {"host": "imap.send.test", "port": 993}}],
    }
    base.update(more)
    return base


class FakeSMTP:
    def __init__(self, log, fail=None):
        self.log, self.fail = log, fail

    def send_message(self, msg, from_addr=None, to_addrs=None):
        if self.fail:
            raise self.fail
        self.log.append((from_addr, to_addrs, msg))

    def quit(self):
        pass


class FakeIMAP:
    """Enough of imaplib for read_mailbox. mails is a list of raw bytes; the UID is the position plus 1."""

    def __init__(self, mails, validity="1", fail_fetch=False, names=(b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Junk) "/" "Spam"'), spam=()):
        self.names, self.spam, self.folder = list(names), spam, "INBOX"
        self.mails, self.validity, self.fail_fetch = mails, validity, fail_fetch

    def list(self):
        return "OK", self.names

    def select(self, name, readonly=False):
        assert readonly
        self.folder = name.strip('"')
        return "OK", [b"1"]

    def response(self, name):
        return name, [self.validity.encode()]

    def uid(self, command, *args):
        if command == "SEARCH":
            low = int(args[2].split(":")[0])
            mails = self.mails if self.folder == "INBOX" else self.spam
            hits = [i for i in range(1, len(mails) + 1) if i >= low] or ([len(mails)] if mails else [])
            return "OK", [" ".join(map(str, hits)).encode()]
        if self.fail_fetch:
            return "NO", [None]
        raw = (self.mails if self.folder == "INBOX" else self.spam)[int(args[0]) - 1]
        if "SIZE" in args[1]:
            return "OK", [b"1 (RFC822.SIZE %d)" % len(raw)]
        return "OK", [(b"1 (BODY[] {%d}" % len(raw), raw), b")"]

    def logout(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for key in ("T_SIGN", "T_EXPORT", "T_PASS"):
            os.environ[key] = "made-up-" + key
        self.mail, self.junk, self.sent, self.unsubs = [], [], [], []
        self.setup_config()

    def setup_config(self, **more):
        self.cfg = Config(json.loads(json.dumps(settings(**more))), self.root)
        self.con = db.connect(self.cfg.data_dir)
        self.addCleanup(self.con.close)
        db.set_state(self.con, "inbox_test", json.dumps({"at": db.iso(NOW - timedelta(days=1)), "inbox": 9, "total": 10, "mailboxes": [b["email"] for b in self.cfg.mailboxes]}))
        self.con.execute("DELETE FROM warmup")
        for box in self.cfg.mailboxes:
            warmup.record(self.con, NOW - timedelta(days=40), box["email"], "two-way")
            warmup.record(self.con, NOW - timedelta(days=20), box["email"], "placement", 3, 3)

    def person(self, email="pat@realty.test", checked=True, now=NOW):
        path = self.root / "p.csv"
        path.write_text(f"email,first_name,last_name,company\n{email},Pat,Rivera,Realty\n")
        people.import_contacts(self.con, path, "test", now)
        if checked:
            path.write_text(f"email,status\n{email},safe\n")
            people.import_checks(self.con, path, now)
        return self.con.execute("SELECT id FROM contacts WHERE email=?", (email.lower(),)).fetchone()["id"]

    def draft(self, email="pat@realty.test", step=1, body=BODY, approve=True, author="owner", subject="your doral office"):
        path = self.root / "d.json"
        path.write_text(json.dumps([{"email": email, "step": step, "subject": subject, "body": body, "author": author,
                                     "fact": "two offices", "fact_url": "https://realty.test/team"}]))
        out = drafts.import_drafts(self.con, path, NOW, 120)
        self.assertEqual(out["problems"], [])
        did = self.con.execute("SELECT MAX(id) i FROM drafts").fetchone()["i"]
        if approve:
            drafts.approve(self.con, self.cfg, did, NOW)
        return did

    def go(self, now=NOW, send=True, fail=None, imap=None, fetch=None):
        return run.run_once(self.con, self.cfg, now, send, imap or (lambda box: FakeIMAP(self.mail, spam=self.junk)),
                            lambda box: FakeSMTP(self.sent, fail), fetch or (lambda cfg: self.unsubs))

    def reply(self, text, frm="pat@realty.test", headers="", thread=True):
        ref = f"In-Reply-To: {self.sent[-1][2]['Message-ID']}\r\n" if thread and self.sent else ""
        n = len(self.mail)
        self.mail.append(f"From: Pat <{frm}>\r\nTo: sam@send.test\r\nSubject: Re: your doral office\r\nMessage-ID: <m{n}@realty.test>\r\n{ref}{headers}\r\n{text}\r\n".encode())

    def instantly(self, mode="file"):
        self.cfg.d["stop_sync"] = {**self.cfg.d["stop_sync"], "only_sender": False, "instantly": mode}
        db.set_state(self.con, "instantly_file_at", db.iso(NOW))

    def status(self, cid):
        return self.con.execute("SELECT status FROM contacts WHERE id=?", (cid,)).fetchone()["status"]
