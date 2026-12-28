"""Commands. Nothing here prints an email address unless you ask to see one person."""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from . import db, dns, drafts, inbox, move, notes, people, quality, report, review, run, stops, sync, warmup
from .config import Config, ConfigError, domain_of, load_env_file


def parser():
    p = argparse.ArgumentParser(prog="coldmail", description="A small cold email sender. You approve each email.")
    p.add_argument("--home", default=".", help="the folder that holds config.json and data/")
    sub = p.add_subparsers(dest="cmd", required=True)
    add = lambda name, text: sub.add_parser(name, help=text, description=text)
    add("init", "make config.json from the example")
    add("folders", "list the folder names in each mailbox, and which one is the spam folder")
    add("doctor", "list everything that still blocks real sending")
    c = add("check-domain", "check the DNS records of a sending domain"); c.add_argument("domain"); c.add_argument("--dkim", default="", help="the DKIM selector your mailbox company gave you")
    c = add("dns-setup", "show, then add, the mail records of your sending domain at Cloudflare"); c.add_argument("domain"); c.add_argument("records", help="a JSON file with the records from your mailbox company"); c.add_argument("--reports-to", default="", help="where DMARC reports go, such as you@your-sending-domain.com"); c.add_argument("--yes", action="store_true", help="really add them")
    c = add("dns-dmarc", "change what inboxes do with fakes of your domain"); c.add_argument("domain"); c.add_argument("policy", choices=["none", "quarantine"]); c.add_argument("--yes", action="store_true")
    c = add("add-people", "add a CSV list of people"); c.add_argument("csv"); c.add_argument("--source", required=True, help="where the list came from")
    c = add("add-checks", "add the results file from an address checker"); c.add_argument("csv")
    c = add("to-check", "write the addresses that still need checking to a CSV"); c.add_argument("csv")
    c = add("add-drafts", "add drafts from a JSON file"); c.add_argument("json")
    c = add("review", "open the approval page on this computer"); c.add_argument("--port", type=int, default=8765); c.add_argument("--no-browser", action="store_true")
    c = add("run", "read replies, then send what is due"); c.add_argument("--send", action="store_true", help="really send. Without it, this is a practice run")
    c = add("preview", "write one email to a file so you can read exactly what would go out"); c.add_argument("draft", type=int)
    c = add("inbox-test", "send a test to your own inboxes, or record the result"); c.add_argument("action", choices=["send", "record"]); c.add_argument("--subject", default="Notes from today"); c.add_argument("--body-file"); c.add_argument("--in-inbox", type=int); c.add_argument("--total", type=int); c.add_argument("--early", action="store_true", help="a small check in week 2 or 3, with 3 or more of your own inboxes")
    c = add("warm-up", "show how far each mailbox is, or write down what you did"); c.add_argument("action", nargs="?", choices=["show", "record", "people", "today", "send", "lists", "list", "remove"], default="show"); c.add_argument("kind", nargs="?", help="for record: two-way or real-mail. For people and send: the file. For remove: a person number, or nobody"); c.add_argument("--yes", action="store_true", help="for send: you read the notes, send them"); c.add_argument("--mailbox", type=int, default=1); c.add_argument("--count", type=int, default=1)
    c = add("raise-limit", "your yes to the next daily limit"); c.add_argument("--mailbox", type=int, help="the mailbox number"); c.add_argument("--total", type=int, help="most emails a day from all mailboxes together")
    add("stops", "stops and answers from an unknown address, for you to match to a person")
    c = add("link-stop", "say who an unknown stop came from"); c.add_argument("stop", type=int); c.add_argument("who", help="a person number, an email address, or nobody")
    c = add("stop-list", "for another tool that sends for you: hand in its stops and get everyone's back"); c.add_argument("--folder", required=True); c.add_argument("--name", required=True, help="the name of that tool"); c.add_argument("--others", required=True, help="names of the other senders, with commas"); c.add_argument("--add", help="a CSV of that tool's own stops"); c.add_argument("--out", required=True, help="where to write the full list"); c.add_argument("--max-age-hours", type=int, default=24)
    c = add("block", "never email this address or @domain again"); c.add_argument("value"); c.add_argument("--reason", default="added by hand")
    c = add("block-file", "block everyone in a CSV"); c.add_argument("csv"); c.add_argument("--from-instantly", action="store_true", help="this file holds all stops, bounces and complaints from Instantly today")
    add("replies", "show new replies, and the ones read as a stop")
    c = add("label", "correct the label on a reply"); c.add_argument("reply", type=int); c.add_argument("label", choices=inbox.OWNER_LABELS)
    c = add("check-reply", "check an answer you are about to send. It sends nothing"); c.add_argument("reply", type=int, help="the number from replies"); c.add_argument("file", help="a text file with your answer"); c.add_argument("--facts", default="target.md")
    add("results", "what happened to the people you emailed, also for each pattern")
    c = add("holdout", "leave some people out by chance, to compare with"); c.add_argument("source", help="the --source name of the list"); c.add_argument("--percent", type=int, choices=range(5, 51), metavar="5-50", default=20)
    add("sort-replies", "let the model on this computer label new replies")
    add("report", "the counts")
    add("stop", "the off switch: nothing sends until you run start")
    add("start", "turn the off switch back off")
    c = add("resume", "clear an automatic stop after you fixed the cause"); c.add_argument("--fixed", required=True, help="what you fixed")
    c = add("export-instantly", "write approved emails to a CSV for Instantly"); c.add_argument("csv")
    c = add("to-instantly", "move the same mailboxes to Instantly, step by step"); c.add_argument("action", nargs="?", choices=["show", "start", "connect", "finish", "back", "history"], default="show"); c.add_argument("csv", nargs="?", help="for history: the file to write"); c.add_argument("--yes", action="store_true", help="really do it")
    c = add("check-sequence", "check the shared follow-ups of a long Instantly sequence. It sends nothing"); c.add_argument("json")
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
        if a.cmd == "stop-list":  # needs no config.json, so any tool can call it
            add = people.read_dnc_file(Path(a.add).expanduser()) if a.add else ()
            rows = sync.exchange(Path(a.folder).expanduser(), a.name, [n.strip() for n in a.others.split(",") if n.strip()], now, a.max_age_hours, add)
            people.write_list(Path(a.out).expanduser(), sorted((value, kind, db.iso(now)) for kind, value in rows))
            print(f"{len(rows)} on the shared stop list. Every sender's list is here and fresh.")
            return 0
        if a.cmd == "check-sequence":  # needs no config.json
            steps = json.loads(Path(a.json).expanduser().read_text())
            issues = move.check_sequence(steps)
            print("\n".join("- " + w for w in issues) if issues else f"Nothing found. {len(steps) + 2} emails for one person at most. Read each one yourself before it goes into Instantly.")
            return 1 if issues else 0
        load_env_file(home)
        if a.cmd in ("dns-setup", "dns-dmarc"):
            path = home / "config.json"
            if not path.exists():
                raise ConfigError("run init first and put your main domain in never_send_from, so its records are safe")
            never = json.loads(path.read_text()).get("never_send_from", [])
            if not never or any("your-main-domain" in d for d in never):
                raise ConfigError("put your main domain in never_send_from in config.json first, so its records are safe")
            if a.cmd == "dns-setup":
                lines = dns.setup(a.domain, json.loads(Path(a.records).expanduser().read_text()), never, a.reports_to, a.yes)
            else:
                lines = dns.dmarc(a.domain, a.policy, never, a.yes)
            print("\n".join(lines))
            return 0
        cfg = Config.load(home)
        con = db.connect(cfg.data_dir)
        return command(a, cfg, con, now)
    except (ConfigError, people.ListError, drafts.DraftError, run.Busy, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Stopped: something could not be reached ({type(exc).__name__}).", file=sys.stderr)
        return 2


def command(a, cfg, con, now) -> int:
    path = lambda x: Path(x).expanduser()
    if a.cmd == "doctor":
        issues = [w for w in run.blockers(con, cfg, now) if "outside your sending hours" not in w]
        print("\n".join(warmup.stages(con, cfg, now)))
        print(f"Stop lists last synced (UTC): {db.get_state(con, 'stops_synced', 'never')}\n")
        print("\n".join("- " + w for w in issues) if issues else "Everything is ready. run --send will send real email.")
        return 1 if issues else 0
    if a.cmd == "folders":
        for number, box in enumerate(cfg.mailboxes, 1):
            client = inbox.open_imap(box)
            try:
                spam = inbox.spam_folders(box, client)
                print(f"Mailbox {number}: " + ", ".join(name for _, name in inbox.list_folders(client)))
            finally:
                client.logout()
            print("  Spam folder that is read too: " + (", ".join(spam) or "NOT FOUND. Add its name to spam_folders, or set no_spam_folder to true if there is none"))
        return 0
    if a.cmd == "add-people":
        print(json.dumps(people.import_contacts(con, path(a.csv), a.source, now)))
    elif a.cmd == "add-checks":
        print(json.dumps(people.import_checks(con, path(a.csv), now)))
    elif a.cmd == "to-check":
        old = db.iso(now - timedelta(days=max(cfg["verified_max_age_days"] - 7, 0)))  # a check that runs out within a week counts as old
        rows = [r["email"] for r in con.execute("SELECT email FROM contacts WHERE status='new' AND (check_result IS NULL OR (check_result='ok' AND checked_at<?))", (old,)) if not people.is_blocked(con, r["email"])]
        with open(path(a.csv), "w", newline="") as handle:
            path(a.csv).chmod(0o600)
            csv.writer(handle).writerows([["email"], *[[r] for r in rows]])
        print(f"{len(rows)} addresses written.")
    elif a.cmd == "add-drafts":
        out = drafts.import_drafts(con, path(a.json), now, cfg["max_words"], cfg.get("sender", {}).get("name", ""))
        print(f"{out['added']} added, {out['skipped']} already there.")
        print("\n".join("- " + p for p in out["problems"]))
        for warning in drafts.too_many_blanks(con):
            print("- " + warning)
        flagged = quality.flags(con)
        if flagged:
            print(f"{len(flagged)} drafts need another look before review:")
            print("\n".join(f"- draft {n}: " + "; ".join(why) for n, why in flagged.items()))
        return 1 if out["problems"] else 0
    elif a.cmd == "review":
        review.serve(cfg, a.port, not a.no_browser)
    elif a.cmd == "run":
        with run.one_at_a_time(cfg):
            for line in notes.check_lists(con, cfg, now) if a.send else ():
                print(line)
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
        if a.from_instantly:
            db.set_state(con, "instantly_file_at", db.iso(now))
            print("Now upload data/do-not-contact.csv to the block list in Instantly.")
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
    elif a.cmd == "check-reply":
        row = con.execute("SELECT i.kind, i.text, i.label, c.email FROM inbound i JOIN contacts c ON c.id=i.contact_id WHERE i.id=?", (a.reply,)).fetchone()
        if not row:
            raise drafts.DraftError("no reply has that number")
        if row["kind"] == "stop" or row["label"] in ("stop", "angry") or inbox.says_stop(row["text"] or "") or people.is_blocked(con, row["email"]):
            print("- Do not answer. This person asked for no more email.")
            return 1
        facts = path(a.facts)
        issues = quality.reply_problems(path(a.file).read_text(), facts.read_text() if facts.exists() else "")
        print("\n".join("- " + w for w in issues) if issues else "Nothing found. Read it once more, then send it yourself.")
        return 1 if issues else 0
    elif a.cmd == "results":
        print(report.results(con))
    elif a.cmd == "holdout":
        out = report.hold_out(con, now, a.source, a.percent)
        print(f"{out[0]} of {out[1]} people were left out by chance. They get no email.")
    elif a.cmd == "sort-replies":
        if not cfg["local_model"]:
            raise ConfigError("local_model is empty in config.json")
        print(json.dumps(inbox.sort_replies(con, cfg, now)))
    elif a.cmd == "stops":
        rows = stops.waiting(con)
        for r in rows:
            print(clean(f"[{r['id']}] {r['text']}"))
            for p in r["people"]:
                print(clean(f"    person {p['id']}: {p['first_name']} {p['last_name']}, {p['company']} ({p['why']})"))
            print("    Follow-ups from that mailbox wait until you answer." if r["hold_all"] else "    These people get no email until you answer.")
        print(f"{len(rows)} to look at." + (" Answer with: link-stop NUMBER PERSON, or link-stop NUMBER nobody" if rows else ""))
    elif a.cmd == "link-stop":
        stops.answer(con, cfg, now, a.stop, a.who)
        print("Saved." if a.who == "nobody" else "Saved. That person gets no more email.")
    elif a.cmd == "warm-up":
        if a.action == "record":
            if a.kind not in ("two-way", "real-mail") or a.count < 1:
                raise ConfigError("say what you did: two-way or real-mail")
            warmup.record(con, now, mailbox(cfg, a.mailbox)["email"], a.kind, a.count)
        if a.action in ("people", "send", "remove") and not a.kind:
            raise ConfigError("give the file name too, or the person number for remove")
        if a.action == "people":
            out = notes.add_people(con, path(a.kind), now)
            print(f"{out['added']} added. {out['no_yes']} have no yes yet. {out['left_out']} left out: no name, a broken address, blocked, or on your cold list.")
        elif a.action == "today":
            print(json.dumps(notes.today(con, cfg, now), indent=2, ensure_ascii=False))
        elif a.action == "list":
            print(clean("\n".join(notes.list_people(con)) or "Nobody yet."))
        elif a.action == "remove":
            print(notes.remove(con, now, a.kind))
        elif a.action == "lists":
            print("\n".join(notes.check_lists(con, cfg, now, again=True)))
        elif a.action == "send":
            return warm_send(a, cfg, con, now)
        else:
            print("\n".join([*warmup.stages(con, cfg, now), notes.summary(con)]))
    elif a.cmd == "raise-limit":
        if a.total:
            if a.total > cfg["daily_total"]:
                raise ConfigError("set daily_total in config.json to that number first")
            db.set_state(con, "total_ok", a.total)
            db.event(con, now, "limit_raised", None, f"total {a.total}")
            print(f"Up to {warmup.total(con, cfg)} emails a day from all mailboxes together.")
        elif a.mailbox:
            print(f"Up to {warmup.raise_step(con, cfg, mailbox(cfg, a.mailbox)['email'], now)} a day from that mailbox.")
        else:
            raise ConfigError("give --mailbox or --total")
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
        warmup.reset(con, cfg)
        print("Cleared. The counts that stop sending start again from zero, and each mailbox goes back to its first daily limit.")
    elif a.cmd == "export-instantly":
        with run.one_at_a_time(cfg):
            if move.stage(con) == "moving":
                raise ConfigError("open follow-ups still go out from here, and two programs must not share a mailbox. Run to-instantly finish first")
            run.pull_stops(con, cfg, now)
            if run.off_switch(cfg) or db.get_state(con, "halt"):
                raise ConfigError("sending is stopped, so nobody is handed over. Run doctor to see why")
            out = report.export_instantly(con, cfg, path(a.csv), now)
        print(f"{out['written']} people written, {out['with_follow_up']} with a follow-up. This sender will not email them.")
        if out["left_out"]:
            print(f"- {out['left_out']} left out: blocked, not checked in the last {cfg['verified_max_age_days']} days, changed after you approved, a coworker is already in a conversation or said stop, the follow-up is not approved yet, or a text starts with = + - or @.")
    elif a.cmd == "to-instantly":
        return to_instantly(a, cfg, con, now)
    elif a.cmd == "export-training":
        print(f"{report.write_training(con, cfg, path(a.jsonl), a.private_details_removed)} records written.")
    return 0


def warm_send(a, cfg, con, now) -> int:
    items = json.loads(Path(a.kind).expanduser().read_text())
    for note in notes.check_notes(con, cfg, items, now):
        print(clean(f"To {note['first_name']}, from mailbox {note['mailbox']}\nSubject: {note['subject']}\n{note['body']}\n"))
    if not a.yes:
        print("Nothing was sent. Read them, then add --yes.")
        return 0
    if run.off_switch(cfg):
        raise ConfigError("the off switch is on")
    with run.one_at_a_time(cfg):
        run.read_all(con, cfg, now)  # an answer or a stop from this morning counts first
        print("\n".join(notes.check_lists(con, cfg, now)))
        print(f"{notes.send(con, cfg, items, now, run.open_smtp)} notes sent.")
    return 0


def to_instantly(a, cfg, con, now) -> int:
    if a.action in ("start", "finish", "back") and not a.yes:
        raise ConfigError({"start": "from then on this program emails no new people. Add --yes to do it",
                           "finish": "from then on only Instantly sends from these mailboxes. Add --yes to do it",
                           "back": "pause the campaigns in Instantly first, or people get two emails. Then add --yes"}[a.action])
    if a.action == "history":
        if not a.csv:
            raise ConfigError("give a file name, for example already-emailed.csv")
        print(f"{move.history(con, Path(a.csv).expanduser())} people written.")
        return 0
    with run.one_at_a_time(cfg):  # never in the middle of a send
        if a.action == "start":
            move.start(con, now)
        elif a.action == "finish":
            run.pull_stops(con, cfg, now)
            move.finish(con, now)
        elif a.action == "back":
            move.back(con, now)
        elif a.action == "connect":
            print("\n".join(move.connect(con, cfg, now, a.yes)))
            return 0
    print("\n".join(move.show(con, cfg, now)))
    return 0


def inbox_test(a, cfg, con, now) -> int:
    if a.action == "record":
        if a.in_inbox is None or not a.total or not 0 <= a.in_inbox <= a.total:
            raise ConfigError("give --in-inbox and --total, for example --in-inbox 9 --total 10")
        boxes = json.loads(db.get_state(con, "inbox_test_sent", "[]"))
        if not boxes:
            raise ConfigError("run inbox-test send first")
        for box in boxes:
            warmup.record(con, now, box, "placement", a.in_inbox, a.total)
        if a.total < 10 and a.in_inbox / a.total >= 0.8:
            print("Good early check, written down. The final test needs at least 10 inboxes.")
            return 0
        db.set_state(con, "inbox_test", json.dumps({"at": db.iso(now), "inbox": a.in_inbox, "total": a.total, "mailboxes": boxes}))
        ok = run.inbox_test_ok(con, cfg, now)
        print("Passed." if ok else "Not passed. It needs at least 10 inboxes and 8 of every 10 in the main inbox.")
        return 0 if ok else 1
    seeds = cfg.get("seed_inboxes", [])
    if not seeds or run.off_switch(cfg):
        raise ConfigError("add your own inboxes to seed_inboxes first, and check the off switch")
    body = path_text(a.body_file) if a.body_file else "Hi, this is a short test note from my new mailbox. No reply needed."
    need = max(3 if a.early else 10, len(cfg.mailboxes))
    if len(seeds) < need:
        raise ConfigError(f"seed_inboxes needs at least {need} of your own inboxes")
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
            warmup.record(con, now, box["email"], "test-sent")
        finally:
            client.quit()
    db.set_state(con, "inbox_test_sent", json.dumps(sorted(used)))
    print(f"{sent} test emails sent to your own inboxes. Look in each one, count the main inbox, then run inbox-test record.")
    return 0


def mailbox(cfg, number):
    if not 1 <= number <= len(cfg.mailboxes):
        raise ConfigError("there is no mailbox with that number")
    return cfg.mailboxes[number - 1]


def clean(text):
    """No control codes from strangers on the screen."""
    return "".join(c for c in text if c in "\n\t" or c.isprintable())


def path_text(name):
    return Path(name).expanduser().read_text()
