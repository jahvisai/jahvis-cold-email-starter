"""Stops shared between tools, spam folders, unclear stops, warm-up limits and the hand-over to Instantly. All people are made up."""
import contextlib
import io
import json
import threading
from datetime import timedelta

from coldmail import cli, db, drafts, inbox, people, report, review, run, stops, sync, warmup
from coldmail.config import Config, ConfigError
from coldmail.people import ListError

from .helpers import BODY, NOW, RULES, Base, FakeIMAP, settings

DAY = timedelta(days=1)


class SharedStops(Base):
    def share(self, **more):
        self.folder = self.root / "shared"; self.folder.mkdir(exist_ok=True)
        self.cfg.d["stop_sync"] = {**self.cfg.d["stop_sync"], "only_sender": False, "folder": str(self.folder), "others": ["bot"], **more}

    def test_a_stop_in_any_tool_blocks_the_others(self):
        self.share()
        cid = self.person(); self.draft()
        sync.exchange(self.folder, "bot", [], NOW, add={("email", "pat@realty.test")})  # the other tool hears a stop
        self.go()
        self.assertEqual((self.sent, self.status(cid)), ([], "stopped"))
        people.block(self.con, NOW, "kim@firm.test", "asked to stop")  # we hear one
        self.go()
        self.assertIn(("email", "kim@firm.test"), sync.exchange(self.folder, "bot", ["coldmail"], NOW))

    def test_syncing_again_adds_nothing_and_loses_nothing(self):
        self.share()
        people.block(self.con, NOW, "@firm.test", "asked", "domain")
        sync.exchange(self.folder, "bot", [], NOW, add={("email", "a@b.test")})
        for _ in range(3):
            sync.sync_all(self.con, self.cfg, NOW)
        want = {("domain", "firm.test"), ("email", "a@b.test")}
        self.assertEqual(sync.read_shared(self.folder, "coldmail"), want)
        self.assertEqual(sync.blocked_rows(self.con), want)
        self.con.execute("DELETE FROM blocked")  # a new computer with an empty file
        sync.sync_all(self.con, self.cfg, NOW)
        self.assertEqual(sync.read_shared(self.folder, "coldmail"), want)

    def test_missing_damaged_or_old_list_sends_nothing(self):
        self.share(); self.person(); self.draft()
        path = self.folder / "stops-bot.json"
        def missing(): path.unlink(missing_ok=True)
        def damaged(): sync.publish(self.folder, "bot", {("email", "a@b.test")}, NOW); path.write_text(path.read_text().replace("a@b", "c@b"))
        def not_json(): path.write_text("{")
        def old(): missing(); sync.publish(self.folder, "bot", set(), NOW - timedelta(hours=25))
        def future(): missing(); sync.publish(self.folder, "bot", set(), NOW + timedelta(hours=2))
        for break_it in (missing, damaged, not_json, old, future):
            with self.subTest(break_it.__name__):
                break_it()
                out = self.go()
                self.assertEqual(self.sent, [])
                self.assertIn("shared stop list of bot", " ".join(out["why"]))
                with self.assertRaises(ListError):
                    run.pull_stops(self.con, self.cfg, NOW, lambda b: FakeIMAP([]), lambda c: [])
        missing(); sync.publish(self.folder, "bot", set(), NOW)
        self.assertEqual(self.go()["sent"], 1)

    def test_a_stop_during_the_run_counts(self):
        self.share(); self.person(); self.draft()
        sync.publish(self.folder, "bot", set(), NOW)
        calls = []
        def fetch(cfg):
            calls.append(1)
            if len(calls) == 2:  # after the first sync, right before the email
                sync.publish(self.folder, "bot", {("email", "pat@realty.test")}, NOW)
            return []
        self.go(fetch=fetch)
        self.assertEqual((len(calls), self.sent), (2, []))

    def test_not_set_up_blocks_sending(self):
        for bad in ({"only_sender": False}, {"only_sender": True, "others": ["bot"]}, {"only_sender": False, "others": ["bot"]}, {"only_sender": False, "instantly": "yes"}):
            self.setup_config(stop_sync=bad)
            self.person(); 
            with self.subTest(bad):
                self.assertIn("stop_sync", " ".join(run.blockers(self.con, self.cfg, NOW)))

    def test_doctor_shows_the_last_sync(self):
        self.assertIn("never synced", " ".join(run.blockers(self.con, self.cfg, NOW)))
        self.go()
        self.assertNotIn("synced", " ".join(run.blockers(self.con, self.cfg, NOW)))
        self.assertIn("last synced", " ".join(run.blockers(self.con, self.cfg, NOW + 2 * DAY)))

    def test_file_way_with_instantly_needs_a_fresh_file(self):
        self.instantly(); self.person(); self.draft()
        self.assertEqual(self.go(now=NOW + 2 * DAY)["sent"], 0)
        self.assertEqual(self.go()["sent"], 1)

    def test_command_for_other_tools(self):
        self.share()
        own = self.root / "own.csv"; own.write_text("email\nx@y.test\n")
        out = io.StringIO()
        args = ["stop-list", "--folder", str(self.folder), "--name", "bot", "--others", "coldmail", "--add", str(own), "--out", str(self.root / "all.csv")]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(cli.main(args), 2)  # our list is not there yet, so that tool may not send
            from datetime import datetime, timezone
            sync.publish(self.folder, "coldmail", {("domain", "firm.test")}, datetime.now(timezone.utc))
            self.assertEqual(cli.main(args), 0)
        self.assertEqual({r for _, r in people.read_dnc_file(self.root / "all.csv")}, {"x@y.test", "firm.test"})
        self.assertNotIn("x@y.test", out.getvalue())


class SpamFolder(Base):
    def test_stop_or_bounce_in_spam_is_read(self):
        cid = self.person(); self.draft(); self.go(); self.draft(step=2, body="Last one. A tip: ask who is waiting.")
        self.reply("baja"); self.junk, self.mail = self.mail, []
        self.go(NOW + 7 * DAY)
        self.assertEqual((len(self.sent), self.status(cid)), (1, "stopped"))
        self.assertTrue(people.is_blocked(self.con, "pat@realty.test"))

    def test_finds_the_folder_by_flag_or_name(self):
        for row, name in ((b'(\\Junk) "/" "Ongewenst"', "Ongewenst"), (b'() "." INBOX.Junk', "INBOX.Junk"), (b'() "/" "[Gmail]/Spam"', "[Gmail]/Spam"),
                          (b'() "/" "Correo no deseado"', "Correo no deseado"), ((b'() "/" {4}', b"Junk"), "Junk")):
            self.assertEqual(inbox.spam_folders({}, FakeIMAP([], names=(b'() "/" "INBOX"', row, b""))), [name])
        self.assertEqual(inbox.spam_folders({}, FakeIMAP([], names=(b'() "/" "Junk drawer"', b'(\\Noselect) "/" "Spam"'))), [])

    def test_no_spam_folder_blocks_until_confirmed(self):
        self.person(); self.draft()
        none = lambda box: FakeIMAP([], names=(b'() "/" "INBOX"',))
        self.assertIn("spam folder", " ".join(self.go(imap=none)["why"]))
        self.cfg.mailboxes[0]["no_spam_folder"] = True
        self.assertEqual(self.go(imap=none)["sent"], 1)


class ClearStops(Base):
    def test_phrases(self):
        for text in ("please stop messaging me", "Remove me", "no me escribas", "No me escriba mas", "Baja.", "deme de baja", "Please don't email me again", "no quiero recibir correos"):
            self.assertTrue(inbox.says_stop(text), text)
        for text in ("no me enviaste el enlace", "No me llego el archivo, lo puedes mandar?", "We work in Baja California", "The bus stop is near us", "Responda baja y no le escribo m\u00e1s."):
            self.assertFalse(inbox.says_stop(text), text)

    def test_stop_with_a_job_change_never_reaches_the_model(self):
        for text in ("I changed jobs last month. Please stop messaging me.", "Pat no longer works here. Please stop messaging me."):
            self.setUp()
            self.person(); self.draft(); self.go(); self.reply(text); self.go()
            asked = []
            inbox.sort_replies(self.con, self.cfg, NOW, lambda m, t: asked.append(t) or "interested")
            self.assertEqual(asked, [])
            self.assertTrue(people.is_blocked(self.con, "pat@realty.test"))

    def test_fixed_rules_go_before_the_model(self):
        self.person(); self.draft(); self.go(); self.reply("ok"); self.go()
        self.con.execute("UPDATE inbound SET text='please stop messaging me'")  # as if an older version had missed it
        self.cfg.d["local_model"] = "m"
        inbox.sort_replies(self.con, self.cfg, NOW, lambda m, t: self.fail("the model was asked"))
        self.assertTrue(people.is_blocked(self.con, "pat@realty.test"))

    def test_spanish_stop_line(self):
        self.cfg.d["sender"]["spanish_stop_line"] = True
        self.person(); self.draft(); self.go()
        text = self.sent[0][2].get_content()
        self.assertIn("Responda baja", text)
        self.assertEqual(text.count("Sam Lee"), 1)
        self.reply("Tell me more\n\n" + text); self.go()
        self.assertEqual(self.con.execute("SELECT status FROM contacts").fetchone()[0], "replied")


class UnclearStops(Base):
    def begin(self):
        self.cid = self.person(); self.draft(); self.go(); self.draft(step=2, body="Last one. A tip: ask who is waiting.")
        self.other = self.person("lee@else.test")
        self.later = NOW + 7 * DAY

    def incoming(self, text, subject="hello", frm="assistant@private.test"):
        self.mail.append(f"From: <{frm}>\r\nSubject: {subject}\r\nMessage-ID: <q{len(self.mail)}@x.test>\r\n\r\n{text}\r\n".encode())

    def test_matching_person_waits_for_the_owner(self):
        for text, subject in (("Please stop emailing Pat Rivera", "hello"), ("stop", "Re: your doral office"), ("stop. You wrote to pat@realty.test", "x")):
            self.setUp(); self.begin()
            self.incoming(text, subject); self.go(self.later)
            row = stops.waiting(self.con)[0]
            with self.subTest(text):
                self.assertEqual([p["id"] for p in row["people"]], [self.cid])
                self.assertEqual((len(self.sent), self.status(self.cid)), (1, "active"))  # held, not blocked
                self.assertEqual(self.status(self.other), "new")
                self.assertTrue(people.is_blocked(self.con, "assistant@private.test"))
                stops.answer(self.con, self.cfg, NOW, row["id"], str(self.cid))
                self.assertTrue(people.is_blocked(self.con, "pat@realty.test"))
                self.go(self.later)
                self.assertEqual(len(self.sent), 1)

    def test_no_clue_holds_follow_ups_only(self):
        self.begin(); self.draft("lee@else.test")
        self.incoming("Stop emailing me please"); self.go(self.later)
        self.assertEqual([to for _, to, _ in self.sent], [["pat@realty.test"], ["lee@else.test"]])
        row = stops.waiting(self.con)[0]
        self.assertTrue(row["hold_all"])
        stops.answer(self.con, self.cfg, NOW, row["id"], "nobody")
        self.go(self.later + timedelta(minutes=1))
        self.assertEqual(len(self.sent), 3)

    def test_adverts_with_an_unsubscribe_line_hold_nobody(self):
        self.begin()
        self.incoming("Big sale. Unsubscribe here https://shop.test/u", "sale"); self.go(self.later)
        self.assertEqual((stops.waiting(self.con), len(self.sent)), ([], 2))

    def test_held_person_is_not_handed_to_instantly(self):
        self.begin(); self.instantly()
        self.person("ann@realty.test"); self.draft("ann@realty.test")
        self.incoming("stop. You wrote to pat@realty.test"); self.go(self.later, send=False)
        self.assertEqual(report.export_instantly(self.con, self.cfg, self.root / "i.csv", NOW)["written"], 0)


class WarmUp(Base):
    def test_age_gate(self):
        box = settings()["mailboxes"][0]
        for change, word in (({"started_on": "2027-01-20", "ready_after": "2027-02-01"}, "at least 30 days"), ({"started_on": "2027-01-20", "ready_after": "2027-02-01"}, "still aging"), ({"started_on": None}, "started_on")):
            self.setup_config(mailboxes=[{**box, **change}])
            self.assertIn(word, " ".join(run.blockers(self.con, self.cfg, NOW)))

    def test_history_is_needed(self):
        self.con.execute("DELETE FROM warmup")
        why = " ".join(run.blockers(self.con, self.cfg, NOW))
        self.assertIn("two-way", why); self.assertIn("early inbox check", why)
        warmup.record(self.con, NOW, "sam@send.test", "placement", 9, 10)  # only the final test itself, which is not an early one
        self.assertIn("early inbox check", " ".join(run.blockers(self.con, self.cfg, NOW)))

    def many(self, count=60):
        for i in range(count):
            self.person(f"p{i}@firm{i}.test"); self.draft(f"p{i}@firm{i}.test")

    def fill(self, now, tries=25):
        before = len(self.sent)
        db.set_state(self.con, "inbox_test", json.dumps({"at": db.iso(now), "inbox": 10, "total": 10, "mailboxes": ["sam@send.test"]}))
        for i in range(tries):
            self.go(now=now + timedelta(minutes=i))
        return len(self.sent) - before

    def test_limit_never_goes_up_without_a_yes(self):
        self.many()
        self.assertEqual([self.fill(NOW), self.fill(NOW + 7 * DAY)], [5, 5])
        with self.assertRaises(ConfigError):
            self.assertEqual(warmup.raise_step(self.con, self.cfg, "sam@send.test", NOW), 10)
        self.assertEqual(warmup.raise_step(self.con, self.cfg, "sam@send.test", NOW + 8 * DAY), 10)
        self.assertEqual(self.fill(NOW + 8 * DAY), 10)
        with self.assertRaises(ConfigError):  # one step at a time
            warmup.raise_step(self.con, self.cfg, "sam@send.test", NOW + 8 * DAY)
        warmup.raise_step(self.con, self.cfg, "sam@send.test", NOW + 14 * DAY)
        self.assertEqual(self.fill(NOW + 14 * DAY), 10)  # 15 for the mailbox, still 10 in total
        self.cfg.d["daily_total"] = 20
        self.assertEqual(warmup.total(self.con, self.cfg), 10)

    def test_trouble_slows_down_then_stops(self):
        self.many(10); self.person("a@a.test")
        self.assertEqual(warmup.cap(self.con, self.cfg, "sam@send.test", NOW), 5)
        db.event(self.con, NOW, "complaint", 1)
        self.assertEqual(warmup.cap(self.con, self.cfg, "sam@send.test", NOW), 2)
        self.assertEqual(self.fill(NOW), 2)
        self.assertEqual(warmup.cap(self.con, self.cfg, "sam@send.test", NOW + 8 * DAY), 5)
        for i in range(2, 5):
            db.event(self.con, NOW + 9 * DAY, "bounce_hard", i)
        self.assertEqual(warmup.cap(self.con, self.cfg, "sam@send.test", NOW + 9 * DAY), 2)

    def test_long_pause_starts_slow_again(self):
        self.many(); self.fill(NOW, 1); self.fill(NOW + 7 * DAY, 1); warmup.raise_step(self.con, self.cfg, "sam@send.test", NOW + 7 * DAY)
        self.assertEqual(warmup.cap(self.con, self.cfg, "sam@send.test", NOW + 8 * DAY), 10)
        self.assertEqual(warmup.cap(self.con, self.cfg, "sam@send.test", NOW + 28 * DAY), 5)

    def test_other_mail_uses_the_same_limit(self):
        self.many(10); warmup.record(self.con, NOW, "sam@send.test", "real-mail", 3)
        self.assertEqual(self.fill(NOW), 2)

    def record(self, good, total):
        a = cli.parser().parse_args(["inbox-test", "record", "--in-inbox", str(good), "--total", str(total)])
        with contextlib.redirect_stdout(io.StringIO()):
            return cli.inbox_test(a, self.cfg, self.con, NOW)

    def test_failed_inbox_test_blocks(self):
        db.set_state(self.con, "inbox_test_sent", '["sam@send.test"]')
        self.assertEqual(self.record(3, 3), 0)
        self.assertTrue(run.inbox_test_ok(self.con, self.cfg, NOW))  # a good small check changes nothing
        self.assertEqual(self.record(1, 3), 1)
        self.assertFalse(run.inbox_test_ok(self.con, self.cfg, NOW))
        self.assertEqual(self.record(7, 10), 1)
        self.assertEqual(self.record(8, 10), 0)


class Providers(Base):
    def test_rules_must_be_read_and_allow_it(self):
        for change, word in (({"providers": {}}, "read its rules"), ({"providers": {"mailbox": {**RULES, "allows_cold_email": False}}}, "read its rules"),
                             ({"providers": {"mailbox": {**RULES, "rules_checked_on": "2026-01-01"}}}, "read its rules"),
                             ({"regulated_audience": None}, "regulated"), ({"regulated_audience": True}, "yes in writing")):
            self.setup_config(**change)
            with self.subTest(change):
                self.assertIn(word, " ".join(run.blockers(self.con, self.cfg, NOW)))
        self.setup_config(providers={"mailbox": {**RULES, "needs_unsubscribe_link": True}}, unsubscribe={"mode": "reply"})
        self.assertIn("wants an unsubscribe link", " ".join(run.blockers(self.con, self.cfg, NOW)))
        self.setup_config(regulated_audience=True, providers={"mailbox": {**RULES, "written_yes_on": "2027-01-06"}})
        self.assertNotIn("writing", " ".join(run.blockers(self.con, self.cfg, NOW)))


class HandOver(Base):
    def setUp(self):
        super().setUp(); self.instantly(); self.person(); self.draft()
        self.out = self.root / "i.csv"

    def test_needs_instantly_set_up_and_its_rules_read(self):
        self.cfg.d["providers"] = {"mailbox": RULES}
        with self.assertRaises(ConfigError):
            report.export_instantly(self.con, self.cfg, self.out, NOW)
        self.cfg.d["providers"]["instantly"] = RULES; self.cfg.d["stop_sync"]["instantly"] = ""
        with self.assertRaises(ConfigError):
            report.export_instantly(self.con, self.cfg, self.out, NOW)
        self.assertFalse(self.out.exists())

    def command(self):
        (self.root / "config.json").write_text(json.dumps({k: v for k, v in self.cfg.d.items()}))
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            return cli.main(["--home", str(self.root), "export-instantly", str(self.out)]), err.getvalue()

    def test_a_run_and_an_export_cannot_overlap(self):
        with run.one_at_a_time(self.cfg):
            code, text = self.command()
        self.assertEqual((code, self.out.exists()), (2, False))
        self.assertIn("another run", text)

    def test_failed_sync_hands_nobody_over(self):
        self.cfg.d["dnc_files"] = ["missing.csv"]; self.cfg.d["unsubscribe"] = {"mode": "reply", "url": ""}
        db.set_state(self.con, "instantly_file_at", db.iso(NOW - 400 * DAY))
        self.assertEqual(self.command()[0], 2)
        self.assertFalse(self.out.exists())
        self.assertEqual(self.con.execute("SELECT status FROM drafts").fetchone()[0], "approved")

    def test_shared_stop_just_before_the_export(self):
        path = self.root / "s.csv"; path.write_text("email\npat@realty.test\n"); self.cfg.d["dnc_files"] = ["s.csv"]
        run.pull_stops(self.con, self.cfg, NOW, fetch=lambda c: [])
        self.assertEqual(report.export_instantly(self.con, self.cfg, self.out, NOW)["written"], 0)

    def test_handed_over_steps_are_never_sent_here(self):
        self.draft(step=2, body="Last one. A tip: ask who is waiting.")
        self.assertEqual(report.export_instantly(self.con, self.cfg, self.out, NOW), {"written": 1, "with_follow_up": 1, "left_out": 0})
        for d in (0, 5, 9):
            self.go(NOW + d * DAY)
        self.assertEqual(self.sent, [])


class WebLookup(Base):
    def test_total_dns_failure_is_not_a_pass(self):
        old = report._web_dns, report.shutil.which
        self.addCleanup(lambda: (setattr(report, "_web_dns", old[0]), setattr(report.shutil, "which", old[1])))
        report.shutil.which = lambda name: None
        def down(*a): raise OSError("no network")
        report._web_dns = down
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            self.assertEqual(cli.main(["check-domain", "x.test"]), 2)
        self.assertNotIn("PASS", err.getvalue())
        report._web_dns = lambda name, kind: {"TXT": ["v=spf1 -all"] if name == "x.test" else ["v=DMARC1; p=none"] if name.startswith("_dmarc") else ["v=DKIM1; p=" + "A" * 40], "MX": ["10 mx"]}[kind]
        self.assertTrue(all(ok for _, ok, _ in report.check_domain("x.test", "s1", report._dig)))


class ReviewFindings(Base):
    """Each of these once let something through. Found by an independent review on 2026-12-28."""

    def test_export_refuses_a_wrong_stop_setup(self):
        for bad in ({"only_sender": True, "instantly": "api"}, {"only_sender": False, "others": ["bot"], "instantly": "file"}, {"only_sender": False, "instantly": "API"}):
            self.cfg.d["stop_sync"] = {**self.cfg.d["stop_sync"], "folder": "", "others": [], **bad}
            with self.subTest(bad), self.assertRaises(ConfigError):
                run.pull_stops(self.con, self.cfg, NOW, lambda b: FakeIMAP([]), lambda c: [])

    def test_export_refuses_without_a_spam_folder(self):
        self.person(); self.draft(); self.go(); self.instantly()
        db.set_state(self.con, "spam_folder:sam@send.test", None)
        with self.assertRaises(ConfigError):
            run.pull_stops(self.con, self.cfg, NOW, lambda b: FakeIMAP([], names=(b'() "/" "INBOX"',)), lambda c: [])

    def unknown(self, text, subject="hello", html=False):
        self.setUp(); self.person(); self.draft(); self.go(); self.draft(step=2, body="Last one. A tip: ask who is waiting.")
        kind = "Content-Type: text/html\r\n" if html else ""
        self.mail.append(f"From: <assistant@private.test>\r\nSubject: {subject}\r\nMessage-ID: <z@x.test>\r\n{kind}\r\n{text}\r\n".encode())
        self.go(NOW + 7 * DAY)
        return len(self.sent), stops.waiting(self.con)

    def test_stops_from_unknown_addresses_hold_the_follow_up(self):
        word = '<html xmlns:o="urn:x" xmlns="http://www.w3.org/TR/REC-html40"><body><p>Please stop emailing me.</p></body></html>'
        for text, html in (("She no longer works here. Please stop emailing us.", False), (word, True), ("Please stop emailing me.\r\n\r\nKim Diaz\r\nwww.private.test", False), ("No thanks.", False), ("Not interested", False)):
            sent, waiting = self.unknown(text, html=html)
            with self.subTest(text[:40]):
                self.assertEqual((sent, len(waiting)), (1, 1))
                self.assertTrue(people.is_blocked(self.con, "assistant@private.test"))

    def test_an_answer_from_another_address_waits_too(self):
        sent, waiting = self.unknown("Sure, send it over", "Re: your doral office")
        self.assertEqual((sent, len(waiting)), (1, 1))
        self.assertFalse(people.is_blocked(self.con, "assistant@private.test"))
        stops.answer(self.con, self.cfg, NOW, waiting[0]["id"], "pat@realty.test")
        self.assertEqual(self.con.execute("SELECT status FROM contacts").fetchone()[0], "replied")
        self.assertFalse(people.is_blocked(self.con, "pat@realty.test"))

    def test_normal_mail_holds_nobody(self):
        sent, waiting = self.unknown("Lunch on Friday?", "lunch")
        self.assertEqual((sent, waiting), (2, []))

    def test_two_installs_do_not_wait_for_each_other(self):
        folder = self.root / "s"; folder.mkdir()
        both = {"only_sender": False, "folder": str(folder)}
        self.cfg.d["stop_sync"] = {**self.cfg.d["stop_sync"], **both, "name": "a", "others": ["b"]}
        people.block(self.con, NOW, "x@y.test", "asked")
        with self.assertRaises(ListError):
            sync.sync_all(self.con, self.cfg, NOW)
        self.assertIn(("email", "x@y.test"), sync.exchange(folder, "b", ["a"], NOW))  # our stop is out although our own sync failed
        sync.sync_all(self.con, self.cfg, NOW)

    def test_old_instantly_stops_are_not_passed_on_as_fresh(self):
        folder = self.root / "s"; folder.mkdir()
        self.cfg.d["stop_sync"] = {**self.cfg.d["stop_sync"], "only_sender": False, "folder": str(folder), "others": [], "name": "a", "instantly": "api"}
        def broken(*a): raise ListError("Instantly could not be read")
        for _ in range(2):
            with self.assertRaises(ListError):
                sync.sync_all(self.con, self.cfg, NOW, broken)
            with self.assertRaises(ListError):
                sync.exchange(folder, "b", ["a"], NOW)
        sync.sync_all(self.con, self.cfg, NOW, lambda *a: None)
        sync.exchange(folder, "b", ["a"], NOW)

    def test_a_long_pause_forgets_the_old_yes(self):
        self.person(); self.draft(); self.go()
        db.set_state(self.con, "ramp_step:sam@send.test", 3)
        later = NOW + 20 * DAY
        self.assertEqual(warmup.cap(self.con, self.cfg, "sam@send.test", later), 5)
        self.con.execute("UPDATE drafts SET sent_at=?", (db.iso(later),))
        self.assertEqual(warmup.cap(self.con, self.cfg, "sam@send.test", later + 14 * DAY), 5)


class OldChecks(Base):
    def test_a_check_that_runs_out_can_be_done_again(self):
        import csv, io
        from contextlib import redirect_stdout
        from datetime import datetime, timezone
        from coldmail import cli
        now = datetime.now(timezone.utc)
        for i, days in enumerate((1, 40)):
            self.person(f"p{i}@f{i}.test")
            self.con.execute("UPDATE contacts SET check_result='ok', checked_at=? WHERE email=?", (db.iso(now - days * DAY), f"p{i}@f{i}.test"))
        self.con.commit()
        (self.root / "config.json").write_text(json.dumps(dict(self.cfg.d)))
        out = self.root / "to.csv"
        with redirect_stdout(io.StringIO()):
            code = cli.main(["--home", str(self.root), "to-check", str(out)])
        self.assertIn(code, (0, None))
        self.assertEqual([r["email"] for r in csv.DictReader(out.open())], ["p1@f1.test"])
