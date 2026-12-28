"""Moving the same mailboxes to Instantly, long sequences, and warm-up notes. All people are made up."""
import contextlib
import csv
import io
import json
from datetime import timedelta

from coldmail import cli, db, move, notes, report, run
from coldmail.config import ConfigError
from coldmail.people import ListError
from tests.helpers import NOW, Base, FakeIMAP, FakeSMTP, settings

DAY = timedelta(days=1)


class FakeInstantly:
    def __init__(self, there=(), lie=False):
        self.there, self.lie, self.made = list(there), lie, []

    def __call__(self, cfg, method, path, body=None, rows=True):
        if method == "GET":
            return {"items": [{"email": e} for e in self.there]}
        self.made.append((path, body))
        return {"email": "other@send.test" if self.lie else body["email"]}


class Move(Base):
    def setUp(self):
        super().setUp(); self.instantly()

    def test_no_new_people_but_open_follow_ups_still_go(self):
        self.person(); self.draft(); self.go()
        self.draft(step=2, body="One more idea, Pat: ask each new lead which office is closer. Want the list?")
        self.person("lee@other.test"); self.draft("lee@other.test")
        move.start(self.con, NOW)
        self.assertEqual(move.open_follow_ups(self.con), 1)
        with self.assertRaisesRegex(ConfigError, "1 follow-ups"):
            move.finish(self.con, NOW)
        db.set_state(self.con, "instantly_file_at", db.iso(NOW + 7 * DAY))
        self.go(NOW + 7 * DAY)
        self.go(NOW + 7 * DAY + timedelta(hours=1))
        self.assertEqual([to for _, to, _ in self.sent], [["pat@realty.test"], ["pat@realty.test"]])
        move.finish(self.con, NOW + 8 * DAY)
        self.assertIn("Instantly sends from these mailboxes now", run.blockers(self.con, self.cfg, NOW + 8 * DAY))

    def test_new_people_can_still_be_handed_over_after_the_move(self):
        self.person(); self.draft(); move.start(self.con, NOW); move.finish(self.con, NOW)
        self.assertEqual(report.export_instantly(self.con, self.cfg, self.root / "i.csv", NOW)["written"], 1)

    def test_connect_is_a_plan_until_yes(self):
        self.instantly("api")
        api = FakeInstantly()
        lines = move.connect(self.con, self.cfg, NOW, call=api)
        self.assertEqual(api.made, []); self.assertIn("Nothing was changed", lines[-1])

    def test_connect_sends_the_same_mailbox_and_shows_no_secret(self):
        self.instantly("api")
        api = FakeInstantly()
        move.start(self.con, NOW)
        text = "\n".join(move.connect(self.con, self.cfg, NOW, True, api))
        path, body = api.made[0]
        self.assertEqual((path, body["provider_code"], body["smtp_host"], body["imap_port"], body["daily_limit"]), ("/accounts", 1, "smtp.send.test", 993, 5))
        self.assertEqual(body["imap_password"], "made-up-T_PASS")
        self.assertNotIn("warmup", body)
        for hidden in ("made-up", "sam@send.test"):
            self.assertNotIn(hidden, text)
        self.assertNotIn("made-up", json.dumps([dict(r) for r in self.con.execute("SELECT * FROM events")]))

    def test_connect_twice_adds_nothing(self):
        self.instantly("api")
        api = FakeInstantly(there=["Sam@send.test"])
        move.start(self.con, NOW)
        self.assertIn("already in Instantly", move.connect(self.con, self.cfg, NOW, True, api)[0]); self.assertEqual(api.made, [])

    def test_connect_needs_a_clear_answer_and_stop_lists(self):
        self.instantly("api")
        with self.assertRaises(ListError):
            move.start(self.con, NOW)
            move.connect(self.con, self.cfg, NOW, True, FakeInstantly(lie=True))
        self.cfg.d["stop_sync"]["instantly"] = ""
        with self.assertRaisesRegex(ConfigError, "every stop goes along"):
            move.start(self.con, NOW)
            move.connect(self.con, self.cfg, NOW, True, FakeInstantly())

    def test_nobody_is_handed_over_while_follow_ups_still_go_out_from_here(self):
        (self.root / "config.json").write_text(json.dumps(self.cfg.d)); move.start(self.con, NOW)
        self.assertEqual(cli.main(["--home", str(self.root), "export-instantly", "out.csv"]), 2)
        self.assertFalse((self.root / "out.csv").exists())

    def test_limits_climb_slowly_to_50(self):
        self.assertEqual(move.limits(5), [5, 10, 15, 20, 25, 30, 40, 50]); self.assertEqual(move.limits(50), [50])
        self.assertEqual(move.limits(2)[-1], 50)

    def test_history_has_everyone_we_emailed_and_no_one_else(self):
        self.person(); self.draft(); self.go(); self.person("lee@other.test"); self.draft("lee@other.test")
        out = self.root / "h.csv"
        self.assertEqual(move.history(self.con, out), 1)
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        self.assertEqual([r["Email"] for r in csv.DictReader(out.open())], ["pat@realty.test"])

    def test_export_headers_fit_instantlys_rules(self):
        self.person(); self.draft(); out = self.root / "i.csv"
        report.export_instantly(self.con, self.cfg, out, NOW)
        for name in next(csv.reader(out.open())):
            self.assertTrue(name[0].isupper() and len(name) <= 20, name)

    def test_the_command_asks_first(self):
        (self.root / "config.json").write_text(json.dumps(dict(self.cfg.d)))
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--home", str(self.root), "to-instantly", "start"]), 2)
        self.assertIn("--yes", err.getvalue()); self.assertEqual(move.stage(self.con), "here")


class Sequence(Base):
    GOOD = [{"wait_days": 4, "subject": "", "gives": "a tip", "body": "Hi {{first_name}}, one thing you can try today: put the office name in the first line of your answer."},
            {"wait_days": 5, "subject": "a short example", "gives": "an example", "body": "Here is how two offices can split leads: north of the river to one, south to the other. Want the sheet?"}]

    def test_good_one_passes(self):
        self.assertEqual(move.check_sequence(self.GOOD), [])

    def test_example_file_passes(self):
        from pathlib import Path
        self.assertEqual(move.check_sequence(json.loads((Path(__file__).parent.parent / "examples" / "sequence.example.json").read_text())), [])

    def test_bad_ones_are_named(self):
        for change, word in (({"wait_days": 1}, "at least 3"), ({"body": "Did you get my last email?"}, "something new"), ({"gives": ""}, "gives"),
                             ({"body": "Our customers usually pay $200 for this."}, "price"), ({"subject": "Re: hello"}, "Re:"),
                             ({"body": "Hi {{nickname}}, a tip."}, "blank"), ({"body": "Hi [name], a tip."}, "blank"),
                             ({"body": "See https://a.test and https://b.test"}, "one link"), ({"body": self.GOOD[1]["body"]}, "")):
            with self.subTest(word):
                found = move.check_sequence([{**self.GOOD[0], **change}, self.GOOD[1]])
                self.assertTrue(found and any(word in f for f in found), found)

    def test_never_more_than_ten(self):
        self.assertTrue(any("10 is the most" in w for w in move.check_sequence(self.GOOD * 5)))


class Notes(Base):
    def setUp(self):
        super().setUp()
        self.setup_config(mailboxes=[{**settings()["mailboxes"][0], "started_on": "2027-02-01", "ready_after": "2027-03-03"}])  # 8 days old

    def friends(self, *names, yes="yes"):
        path = self.root / "f.csv"
        path.write_text("email,first_name,how_i_know_them,said_yes\n" + "".join(f"{n}@friend.test,{n.title()},gym,{yes}\n" for n in names))
        return notes.add_people(self.con, path, NOW)

    def note(self, person=1, body="Hi Ann, are you still going on Friday? I can bring the chairs.", now=NOW):
        return notes.send(self.con, self.cfg, [{"person": person, "subject": "friday", "body": body}], now, lambda box: FakeSMTP(self.sent))

    def test_only_people_who_said_yes_and_no_cold_contacts(self):
        self.assertEqual(self.friends("ann", yes=""), {"added": 0, "no_yes": 1, "left_out": 0})
        self.person("bob@friend.test")
        self.assertEqual(self.friends("ann", "bob"), {"added": 1, "no_yes": 0, "left_out": 1})

    def test_the_schedule_grows_and_rests_on_weekends(self):
        box = self.cfg.mailboxes[0]
        self.assertEqual([notes.daily(self.cfg, box, NOW + n * DAY) for n in (-3, 0, 4, 7, 14, 58)], [0, 1, 0, 2, 3, 3])

    def test_one_note_a_day_and_each_person_rests(self):
        self.friends("ann", "bob")
        self.assertEqual([d["person"] for d in notes.today(self.con, self.cfg, NOW)], [1])
        self.assertEqual(self.note(), 1)
        self.assertEqual(notes.today(self.con, self.cfg, NOW + timedelta(hours=1)), [])
        self.assertEqual([d["person"] for d in notes.today(self.con, self.cfg, NOW + DAY)], [2])
        with self.assertRaisesRegex(ConfigError, "not due"):
            self.note(body="Hi Ann, one more thing about Friday.", now=NOW + DAY)

    def test_two_notes_without_an_answer_is_enough_and_an_answer_starts_again(self):
        self.friends("ann"); self.note(); self.note(body="Hi Ann, did the match go well?", now=NOW + 6 * DAY)
        later = NOW + 13 * DAY
        self.assertEqual(notes.today(self.con, self.cfg, later), [])
        self.reply("Yes, we won!", "ann@friend.test", thread=False)
        self.assertEqual(self.go(later)["read"], {"warm answer": 1})
        self.assertEqual(len(notes.today(self.con, self.cfg, later)), 1)

    def test_a_stop_from_a_warm_person_is_a_stop(self):
        self.friends("ann"); self.note()
        self.reply("Please stop emailing me.", "ann@friend.test", thread=False); self.go(NOW + DAY)
        self.assertEqual(notes.ready(self.con, NOW + 30 * DAY), [])
        self.assertTrue(self.con.execute("SELECT 1 FROM blocked WHERE value='ann@friend.test'").fetchone())

    def test_same_text_advert_and_blanks_are_refused(self):
        self.friends("ann", "bob"); self.note()
        for body in ("Hi Ann, are you still going on Friday? I can bring the chairs.", "Buy now, last chance!", "Hi [name], lunch?"):
            with self.assertRaises(ConfigError):
                self.note(2, body, NOW + DAY)
        self.assertEqual(len(self.sent), 1)

    def test_nothing_goes_out_when_stopped(self):
        self.friends("ann"); db.set_state(self.con, "halt", "x")
        with self.assertRaises(ConfigError):
            self.note()
        self.assertEqual(self.sent, [])


    def after(self, text="", frm="ann@friend.test", now=NOW + DAY, **kw):
        self.friends("ann"); self.note(); self.reply(text, frm, **kw); return self.go(now)["read"]

    def blocked(self, value="ann@friend.test"):
        return self.con.execute("SELECT 1 FROM blocked WHERE value=?", (value,)).fetchone() is not None

    def test_no_thanks_is_a_stop_not_an_answer(self):
        for text in ("No thanks", "Not interested."):
            with self.subTest(text):
                self.setUp(); self.after(text, thread=False)
                self.assertTrue(self.blocked()); self.assertEqual(notes.ready(self.con, NOW + 30 * DAY), [])

    def test_stop_in_the_subject(self):
        self.friends("ann"); self.note()
        self.mail.append(b"From: ann@friend.test\r\nSubject: unsubscribe\r\nMessage-ID: <s@x>\r\n\r\n\r\n"); self.go(NOW + DAY)
        self.assertTrue(self.blocked())

    def test_a_bare_no_ends_the_notes_and_blocks_nobody(self):
        self.after("No.", thread=False)
        self.assertFalse(self.blocked()); self.assertEqual(notes.ready(self.con, NOW + 30 * DAY), [])

    def test_a_stop_from_another_address_in_the_same_thread(self):
        self.after("Please stop emailing me.", "ann@work.test")
        self.assertTrue(self.blocked() and self.blocked("ann@work.test"))

    def test_a_stop_nobody_can_place_holds_all_notes(self):
        self.friends("ann", "bob"); self.note()
        self.reply("Please stop emailing me.", "x@else.test", thread=False); self.go(NOW + DAY)
        with self.assertRaisesRegex(ConfigError, "do not know"):
            notes.today(self.con, self.cfg, NOW + DAY)
        notes.remove(self.con, NOW, "nobody")
        self.assertEqual(len(notes.today(self.con, self.cfg, NOW + DAY)), 1)

    def test_a_bounce_ends_it(self):
        self.friends("ann"); self.note()
        self.mail.append(b"From: mailer-daemon@send.test\r\nSubject: failed\r\nMessage-ID: <b@x>\r\nContent-Type: text/plain\r\n\r\nann@friend.test\r\nStatus: 5.1.1\r\n")
        self.assertEqual(self.go(NOW + DAY)["read"], {"bounce_hard": 1}); self.assertTrue(self.blocked())

    def test_a_friends_stop_about_a_cold_contact_holds_that_contact(self):
        from coldmail.stops import held
        self.setup_config()  # an older mailbox, so the cold email may go out
        cid = self.person(); self.draft(); self.assertEqual(self.go()["sent"], 1); self.friends("ann")
        self.note(now=NOW + DAY)
        self.reply("Please stop emailing Pat at pat@realty.test", "ann@friend.test", thread=False); self.go(NOW + DAY)
        self.assertTrue(held(self.con, cid, 2, "active"))

    def test_warm_bounces_and_complaints_count_toward_the_halt(self):
        self.friends("ann", "bob")
        for r in self.con.execute("SELECT * FROM friends").fetchall():
            notes.incoming(self.con, NOW, "sam@send.test", r, "", "complaint", False, True)
        from coldmail.inbox import check_limits
        check_limits(self.con, self.cfg, NOW)
        self.assertIn("spam", db.get_state(self.con, "halt"))

    def test_taking_one_off_keeps_another_stop_open(self):
        self.friends("ann", "bob"); db.set_state(self.con, "warm_hold", "x")
        self.assertIn("still open", notes.remove(self.con, NOW, "2"))
        with self.assertRaises(ConfigError):
            notes.today(self.con, self.cfg, NOW)

    def test_try_later_can_really_be_tried_later(self):
        import smtplib
        self.friends("ann"); items = [{"person": 1, "subject": "friday", "body": "Hi Ann, still on for Friday?"}]
        busy = smtplib.SMTPRecipientsRefused({"ann@friend.test": (451, b"later")})
        with self.assertRaisesRegex(ConfigError, "451"):
            notes.send(self.con, self.cfg, items, NOW, lambda box: FakeSMTP(self.sent, busy))
        self.assertEqual(notes.send(self.con, self.cfg, items, NOW, lambda box: FakeSMTP(self.sent)), 1)

    def test_shared_stop_list_counts_before_notes(self):
        self.friends("ann"); (self.root / "dnc.csv").write_text("email\nann@friend.test\n")
        self.cfg.d["dnc_files"] = ["dnc.csv"]
        run.read_all(self.con, self.cfg, NOW, lambda box: FakeIMAP(self.mail))
        self.assertEqual(notes.today(self.con, self.cfg, NOW), [])
        with self.assertRaisesRegex(ConfigError, "spam folder"):
            db.set_state(self.con, "spam_folder:sam@send.test", None)
            run.read_all(self.con, self.cfg, NOW, lambda box: FakeIMAP(self.mail, names=(b'(\\HasNoChildren) "/" "INBOX"',)))

    def test_a_warm_person_never_becomes_a_cold_contact(self):
        self.friends("ann")
        path = self.root / "c.csv"; path.write_text("email\nann@friend.test\n")
        from coldmail import people
        self.assertEqual(people.import_contacts(self.con, path, "t", NOW)["added"], 0)

    def test_a_file_that_stopped_halfway_runs_again_and_a_name_is_needed(self):
        self.friends("ann")
        class Drops(FakeSMTP):
            def quit(self): raise OSError
        items = [{"person": 1, "subject": "friday", "body": "Hi Ann, still on for Friday?"}]
        self.assertEqual(notes.send(self.con, self.cfg, items, NOW, lambda box: Drops(self.sent)), 1)
        with self.assertRaisesRegex(ConfigError, "went out already"):
            notes.send(self.con, self.cfg, items, NOW, lambda box: FakeSMTP(self.sent))
        self.assertEqual(len(self.sent), 1)
        self.cfg.d["sender"]["name"] = "[YOUR NAME]"
        with self.assertRaisesRegex(ConfigError, "your name"):
            notes.send(self.con, self.cfg, items, NOW, lambda box: FakeSMTP(self.sent))


class Blocklist(Base):
    def test_a_listed_domain_is_looked_up_again_after_resume(self):
        notes.check_lists(self.con, self.cfg, NOW, self.ask("127.0.1.2")); db.set_state(self.con, "halt", None)
        notes.check_lists(self.con, self.cfg, NOW, self.ask("127.0.1.2"))
        self.assertTrue(db.get_state(self.con, "halt"))

    def ask(self, ours, test="127.0.1.2"):
        return lambda name: test if name.startswith("dbltest") else ours

    def test_listed_stops_everything(self):
        text = notes.check_lists(self.con, self.cfg, NOW, self.ask("127.0.1.2"))
        self.assertIn("is on the Spamhaus blocklist", text[0]); self.person(); self.draft()
        self.assertEqual(self.go()["sent"], 0)

    def test_clean_and_only_once_a_day(self):
        self.assertIn("is not on", notes.check_lists(self.con, self.cfg, NOW, self.ask(None))[0])
        self.assertEqual(notes.check_lists(self.con, self.cfg, NOW, self.ask("127.0.1.2")), [])

    def test_no_answer_is_never_called_clean(self):
        def down(name): raise OSError
        for ask in (self.ask(None, None), self.ask(None, "127.255.255.254"), self.ask("127.255.255.254"), down):
            self.assertIn("could not be read", notes.check_lists(self.con, self.cfg, NOW, ask)[0])
        self.assertIsNone(db.get_state(self.con, "halt"))
