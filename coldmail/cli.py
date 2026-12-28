"""Commands. Nothing here prints an email address unless you ask to see one person."""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from . import db, drafts, inbox, people, report, review, run
from .config import Config, ConfigError, domain_of, load_env_file


def parser():
    p = argparse.ArgumentParser(prog="coldmail", description="A small cold email sender. You approve each email.")
    p.add_argument("--home", default=".", help="the folder that holds config.json and data/")
    sub = p.add_subparsers(dest="cmd", required=True)
    add = lambda name, text: sub.add_parser(name, help=text, description=text)
    add("init", "make config.json from the example")
    add("folders", "list the folder names in each mailbox, so you can add the spam folder")
    add("doctor", "list everything that still blocks real sending")
    c = add("check-domain", "check the DNS records of a sending domain"); c.add_argument("domain"); c.add_argument("--dkim", default="", help="the DKIM selector your mailbox company gave you")
    c = add("add-people", "add a CSV list of people"); c.add_argument("csv"); c.add_argument("--source", required=True, help="where the list came from")
    c = add("add-checks", "add the results file from an address checker"); c.add_argument("csv")
    c = add("to-check", "write the addresses that still need checking to a CSV"); c.add_argument("csv")
    c = add("add-drafts", "add drafts from a JSON file"); c.add_argument("json")
    c = add("review", "open the approval page on this computer"); c.add_argument("--port", type=int, default=8765); c.add_argument("--no-browser", action="store_true")
    c = add("run", "read replies, then send what is due"); c.add_argument("--send", action="store_true", help="really send. Without it, this is a practice run")
    c = add("preview", "write one email to a file so you can read exactly what would go out"); c.add_argument("draft", type=int)
    c = add("inbox-test", "send a test to your own inboxes, or record the result"); c.add_argument("action", choices=["send", "record"]); c.add_argument("--subject", default="Notes from today"); c.add_argument("--body-file"); c.add_argument("--in-inbox", type=int); c.add_argument("--total", type=int)
    c = add("block", "never email this address or @domain again"); c.add_argument("value"); c.add_argument("--reason", default="added by hand")
    c = add("block-file", "block everyone in a CSV"); c.add_argument("csv")
    add("replies", "show new replies, and the ones read as a stop")
    c = add("label", "correct the label on a reply"); c.add_argument("reply", type=int); c.add_argument("label", choices=inbox.LABELS)
    add("sort-replies", "let the model on this computer label new replies")
    add("report", "the counts")
    add("stop", "the off switch: nothing sends until you run start")
    add("start", "turn the off switch back off")
    c = add("resume", "clear an automatic stop after you fixed the cause"); c.add_argument("--fixed", required=True, help="what you fixed")
    c = add("export-instantly", "write approved emails to a CSV for Instantly"); c.add_argument("csv")
    c = add("export-training", "write tagged records for a local model"); c.add_argument("jsonl"); c.add_argument("--private-details-removed", action="store_true")
    return p


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    home = Path(a.home).expanduser().resolve()
    now = datetime.now(timezone.utc)
    try:
        if a.cmd == "init":
            home.mkdir(parents=True, exist_ok=True)
            target = home / "config.json"
            if target.exists():
                print("config.json is already here. Nothing changed.")
                return 0
            shutil.copy(Path(__file__).resolve().parent.parent / "examples" / "config.example.json", target)
            target.chmod(0o600)
            print("Made config.json. Fill it in, then run: python3 -m coldmail doctor")
            return 0
        if a.cmd == "stop":  # works even when the settings are broken
            (home / "STOP").write_text(db.iso(now) + "\n")
            print("The off switch is on. Nothing will be sent. Replies are still read.")
            return 0
        if a.cmd == "check-domain":
            rows = report.check_domain(a.domain.lower(), a.dkim)
            for name, ok, meaning in rows:
                print(f"{'PASS' if ok else 'FAIL'}  {name}: {meaning}")
            return 0 if all(ok for _, ok, _ in rows) else 1
        load_env_file(home)
        cfg = Config.load(home)
        con = db.connect(cfg.data_dir)
        return command(a, cfg, con, now)
    except (ConfigError, people.ListError, drafts.DraftError, run.Busy, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2


def command(a, cfg, con, now) -> int:
    path = lambda x: Path(x).expanduser()
    if a.cmd == "doctor":
        issues = [w for w in run.blockers(con, cfg, now) if "outside your sending hours" not in w]
        print("\n".join("- " + w for w in issues) if issues else "Everything is ready. run --send will send real email.")
        return 1 if issues else 0
    if a.cmd == "folders":
        for number, box in enumerate(cfg.mailboxes, 1):
            print(f"Mailbox {number}: " + ", ".join(inbox.folder_names(box)))
        return 0
    if a.cmd == "add-people":
        print(json.dumps(people.import_contacts(con, path(a.csv), a.source, now)))
    elif a.cmd == "add-checks":
        print(json.dumps(people.import_checks(con, path(a.csv), now)))
    elif a.cmd == "to-check":
        rows = [r["email"] for r in con.execute("SELECT email FROM contacts WHERE status='new' AND check_result IS NULL") if not people.is_blocked(con, r["email"])]
        with open(path(a.csv), "w", newline="") as handle:
            path(a.csv).chmod(0o600)
            csv.writer(handle).writerows([["email"], *[[r] for r in rows]])
        print(f"{len(rows)} addresses written.")
    elif a.cmd == "add-drafts":
        out = drafts.import_drafts(con, path(a.json), now, cfg["max_words"])
        print(f"{out['added']} added, {out['skipped']} already there.")
        print("\n".join("- " + p for p in out["problems"]))
        return 1 if out["problems"] else 0
    elif a.cmd == "review":
        review.serve(cfg, a.port, not a.no_browser)
    elif a.cmd == "run":
        with run.one_at_a_time(cfg):
            out = run.run_once(con, cfg, send=a.send)
        print(f"Sent: {out['sent']}. New mail: {out['read'] or 'none'}.")
        if out.get("unreadable"):
            print(f"- {out['unreadable']} email could not be read. Open the mailbox and look at it yourself, in case it says stop.")
        print("\n".join("- " + w for w in out["why"]))
        return 3 if any("could not be read" in w or "stopped" in w for w in out["why"]) else 0
    elif a.cmd == "preview":
        from .message import build
        row = drafts._get(con, a.draft)
        person = con.execute("SELECT * FROM contacts WHERE id=?", (row["contact_id"],)).fetchone()
        first = con.execute("SELECT * FROM drafts WHERE contact_id=? AND step=1 AND status='sent'", (row["contact_id"],)).fetchone() if row["step"] == 2 else None
        target = cfg.data_dir / f"preview-{a.draft}.eml"
        target.write_bytes(build(cfg, person, row, cfg.mailboxes[0], now, first).as_bytes())
        target.chmod(0o600)
        print(f"Written to {target}. It was not sent.")
    elif a.cmd == "inbox-test":
        return inbox_test(a, cfg, con, now)
    elif a.cmd == "block":
        kind, value = people.read_entry(a.value)
        people.block(con, now, value, a.reason, kind, cfg)
        print(f"Blocked: {'everyone at that domain' if kind == 'domain' else 'that person'}. No more emails.")
    elif a.cmd == "block-file":
        rows = people.read_dnc_file(path(a.csv))
        for kind, value in rows:
            people.block(con, now, value, "imported", kind)
        people.export_blocked(con, cfg.data_dir / "do-not-contact.csv")
        print(f"{len(rows)} blocked.")
    elif a.cmd == "replies":
        for r in con.execute("SELECT i.*, c.first_name, c.company FROM inbound i JOIN contacts c ON c.id=i.contact_id WHERE i.kind IN ('reply','stop') AND COALESCE(i.label_by,'')<>'owner' ORDER BY i.id"):
            print(clean(f"[{r['id']}] {r['first_name']}, {r['company']} ({'read as a stop and blocked. Not a stop? Answer by hand' if r['kind'] == 'stop' else 'label: ' + (r['label'] or 'none')})\n{r['text']}\n"))
    elif a.cmd == "label":
        row = con.execute("SELECT i.*, c.email FROM inbound i JOIN contacts c ON c.id=i.contact_id WHERE i.id=?", (a.reply,)).fetchone()
        if not row:
            raise drafts.DraftError("no reply has that number")
        con.execute("UPDATE inbound SET label=?, label_by='owner' WHERE id=?", (a.label, a.reply))
        if a.label in ("stop", "angry"):
            people.block(con, now, row["email"], "asked to stop", cfg=cfg)
        print("Saved.")
    elif a.cmd == "sort-replies":
        if not cfg["local_model"]:
            raise ConfigError("local_model is empty in config.json")
        print(json.dumps(inbox.sort_replies(con, cfg, now)))
    elif a.cmd == "report":
        print(report.report(con, cfg, now))
    elif a.cmd == "start":
        (cfg.root / "STOP").unlink(missing_ok=True)
        print("The off switch is off. Run doctor to see if anything else blocks sending.")
    elif a.cmd == "resume":
        reason = db.get_state(con, "halt")
        db.event(con, now, "resumed", None, f"{reason} | fixed: {a.fixed}")
        db.set_state(con, "limits_from", con.execute("SELECT MAX(id) FROM events").fetchone()[0])
        db.set_state(con, "halt", None)
        print("Cleared. The counts that stop sending start again from zero.")
    elif a.cmd == "export-instantly":
        with run.one_at_a_time(cfg):
            run.pull_stops(con, cfg, now)
            if run.off_switch(cfg) or db.get_state(con, "halt"):
                raise ConfigError("sending is stopped, so nobody is handed over. Run doctor to see why")
            out = report.export_instantly(con, cfg, path(a.csv), now)
        print(f"{out['written']} people written, {out['with_follow_up']} with a follow-up. This sender will not email them.")
        if out["left_out"]:
            print(f"- {out['left_out']} left out: blocked, not checked in the last {cfg['verified_max_age_days']} days, changed after you approved, a coworker is already in a conversation or said stop, the follow-up is not approved yet, or a text starts with = + - or @.")
    elif a.cmd == "export-training":
        print(f"{report.write_training(con, cfg, path(a.jsonl), a.private_details_removed)} records written.")
    return 0


def inbox_test(a, cfg, con, now) -> int:
    if a.action == "record":
        if a.in_inbox is None or not a.total or not 0 <= a.in_inbox <= a.total:
            raise ConfigError("give --in-inbox and --total, for example --in-inbox 9 --total 10")
        boxes = json.loads(db.get_state(con, "inbox_test_sent", "[]"))
        if not boxes:
            raise ConfigError("run inbox-test send first")
        db.set_state(con, "inbox_test", json.dumps({"at": db.iso(now), "inbox": a.in_inbox, "total": a.total, "mailboxes": boxes}))
        ok = run.inbox_test_ok(con, cfg, now)
        print("Passed." if ok else "Not passed. It needs at least 10 inboxes and 8 of every 10 in the main inbox.")
        return 0 if ok else 1
    seeds = cfg.get("seed_inboxes", [])
    if not seeds or run.off_switch(cfg):
        raise ConfigError("add your own inboxes to seed_inboxes first, and check the off switch")
    body = path_text(a.body_file) if a.body_file else "Hi, this is a short test note from my new mailbox. No reply needed."
    if len(seeds) < max(10, len(cfg.mailboxes)):
        raise ConfigError("seed_inboxes needs at least 10 of your own inboxes")
    sent, used = 0, set()
    for i, address in enumerate(seeds):
        box = cfg.mailboxes[i % len(cfg.mailboxes)]
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = box["email"], address, a.subject
        from email.utils import format_datetime, make_msgid
        msg["Date"], msg["Message-ID"] = format_datetime(now), make_msgid(domain=domain_of(box["email"]))
        msg.set_content(body)
        client = run.open_smtp(box)
        try:
            client.send_message(msg)
            sent += 1
            used.add(box["email"])
        finally:
            client.quit()
    db.set_state(con, "inbox_test_sent", json.dumps(sorted(used)))
    print(f"{sent} test emails sent to your own inboxes. Look in each one, count the main inbox, then run inbox-test record.")
    return 0


def clean(text):
    """No control codes from strangers on the screen."""
    return "".join(c for c in text if c in "\n\t" or c.isprintable())


def path_text(name):
    return Path(name).expanduser().read_text()
