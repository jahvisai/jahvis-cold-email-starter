import base64
import contextlib
import csv
import io
import json
import os
import smtplib
import socketserver
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from pathlib import Path

from coldmail import cli, db, drafts, inbox, people, report, review, run
from coldmail.config import Config, ConfigError, load_env_file

from .helpers import BODY, NOW, Base, FakeIMAP, FakeSMTP, settings

BOUNCE = ("From: MAILER-DAEMON@send.test\r\nTo: sam@send.test\r\nSubject: Undelivered\r\nMessage-ID: <b{n}@send.test>\r\nMIME-Version: 1.0\r\n"
          "Content-Type: multipart/report; report-type=delivery-status; boundary=x\r\n\r\n--x\r\nContent-Type: text/plain\r\n\r\nFailed\r\n"
          "--x\r\nContent-Type: message/delivery-status\r\n\r\nReporting-MTA: dns; send.test\r\n\r\nFinal-Recipient: rfc822; {to}\r\nAction: {action}\r\nStatus: {code}\r\n\r\n--x--\r\n")


class Sending(Base):
    def test_sends_one_approved_email_with_footer_and_headers(self):
        cid = self.person(); self.draft()
        self.assertEqual(self.go()["sent"], 1)
        frm, to, msg = self.sent[0]
        text = msg.get_content()
        self.assertEqual((frm, to), ("sam@send.test", ["pat@realty.test"]))
        for part in ("1 Main St", "business offer", "Reply stop", "https://stop.test/u/"):
            self.assertIn(part, text)
        self.assertEqual(msg["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")
        self.assertIn("<https://stop.test/u/", msg["List-Unsubscribe"])
        self.assertNotIn("pat", msg["List-Unsubscribe"])
        self.assertEqual(self.status(cid), "active")

    def test_long_unsubscribe_address_stays_whole(self):
        long = "https://unsubscribe-page-for-my-company.some-long-account-name.workers.test"
        self.setup_config(unsubscribe={**settings()["unsubscribe"], "url": long})
        self.person(); self.draft(); self.go()
        raw = self.sent[0][2].as_bytes()
        unfolded = raw.replace(b"\r\n ", b" ").replace(b"\n ", b" ")
        self.assertRegex(unfolded, rb"(?m)^List-Unsubscribe: ?<" + long.encode() + rb"/u/[0-9a-f]{24}\.[0-9a-f]{32}>, ?<mailto:")

    def test_never_twice(self):
        self.person(); self.draft()
        for _ in range(4):
            self.go()
        self.assertEqual(len(self.sent), 1)

    def test_practice_run_sends_nothing(self):
        self.person(); self.draft()
        out = self.go(send=False)
        self.assertEqual((out["sent"], self.sent), (0, []))

    def test_not_approved_not_sent(self):
        self.person(); self.draft(approve=False)
        self.go()
        self.assertEqual(self.sent, [])

    def test_text_changed_behind_the_approval(self):
        self.person(); did = self.draft()
        self.con.execute("UPDATE drafts SET body='something else' WHERE id=?", (did,))
        self.go()
        self.assertEqual(self.sent, [])

    def test_edit_takes_the_approval_back(self):
        self.person(); did = self.draft(author="claude")
        drafts.edit(self.con, did, "new subject", BODY, NOW, 120)
        row = self.con.execute("SELECT * FROM drafts").fetchone()
        self.assertEqual((row["status"], row["author"]), ("draft", "claude_edited"))

    def test_each_setting_that_blocks_live(self):
        cases = [{"live": False}, {"sender": {**settings()["sender"], "postal_address": "[YOUR POSTAL ADDRESS]"}},
                 {"sender": {**settings()["sender"], "ad_notice": ""}}, {"unsubscribe": {**settings()["unsubscribe"], "url": "http://stop.test"}},
                 {"unsubscribe": {"mode": "none"}}, {"unsubscribe": {**settings()["unsubscribe"], "url": "https://[YOUR PAGE]"}}, {"mailboxes": [{**settings()["mailboxes"][0], "ready_after": "2027-03-01"}]},
                 {"mailboxes": [{**settings()["mailboxes"][0], "password_env": "NOT_SET_ANYWHERE"}]}]
        self.person(); self.draft()
        for case in cases:
            self.cfg = Config(json.loads(json.dumps(settings(**case))), self.root)
            self.go()
            self.assertEqual(self.sent, [], case)

    def test_live_must_be_a_real_true(self):
        with self.assertRaises(ConfigError):
            Config(settings(live="false"), self.root)

    def test_main_domain_can_never_send(self):
        for email in ("sam@main.test", "sam@mail.main.test"):
            with self.assertRaises(ConfigError):
                Config(settings(mailboxes=[{**settings()["mailboxes"][0], "email": email}]), self.root)

    def test_window_weekend_and_skip_date(self):
        self.person(); self.draft()
        self.go(now=NOW + timedelta(hours=8)); self.go(now=NOW + timedelta(days=4))
        self.cfg.d["skip_dates"] = ["2027-02-09"]; self.go()
        self.assertEqual(self.sent, [])

    def test_ramp_then_total(self):
        for i in range(30):
            self.person(f"p{i}@firm{i}.test"); self.draft(f"p{i}@firm{i}.test")
        for i in range(12):
            self.go(now=NOW + timedelta(minutes=i))
        self.assertEqual(len(self.sent), 5)
        self.cfg.d["ramp"] = [[0, 50]]
        for i in range(12):
            self.go(now=NOW + timedelta(minutes=20 + i))
        self.assertEqual(len(self.sent), 10)

    def test_gap_between_emails(self):
        self.cfg.d["min_gap_minutes"] = 12
        for i in range(2):
            self.person(f"p{i}@firm{i}.test"); self.draft(f"p{i}@firm{i}.test")
        self.go(); self.go(now=NOW + timedelta(minutes=5))
        self.assertEqual(len(self.sent), 1)
        self.go(now=NOW + timedelta(minutes=13))
        self.assertEqual(len(self.sent), 2)

    def test_one_person_per_company(self):
        for n in ("a", "b"):
            self.person(f"{n}@firm.test"); self.draft(f"{n}@firm.test")
        self.go(); self.go()
        self.assertEqual(len(self.sent), 1)

    def test_unchecked_or_old_check(self):
        self.person("x@one.test", checked=False); self.draft("x@one.test")
        self.person("y@two.test", now=NOW - timedelta(days=40)); self.draft("y@two.test")
        self.go()
        self.assertEqual(self.sent, [])

    def test_inbox_test_must_pass_and_be_fresh(self):
        self.person(); self.draft()
        for test in (None, {"at": db.iso(NOW), "inbox": 7, "total": 10}, {"at": db.iso(NOW), "inbox": 3, "total": 3},
                     {"at": db.iso(NOW - timedelta(days=31)), "inbox": 10, "total": 10}, {"at": db.iso(NOW), "inbox": 10, "total": 10, "mailboxes": ["other@send.test"]}):
            if test and "mailboxes" not in test:
                test["mailboxes"] = ["sam@send.test"]
            db.set_state(self.con, "inbox_test", test and json.dumps(test))
            self.go()
            self.assertEqual(self.sent, [])

    def test_off_switch(self):
        self.person(); self.draft()
        (self.root / "STOP").write_text("x")
        self.reply("unsubscribe", thread=False)
        out = self.go()
        self.assertEqual((self.sent, out["read"]), ([], {"stop": 1}))

    def test_two_runs_cannot_overlap(self):
        with run.one_at_a_time(self.cfg):
            with self.assertRaises(run.Busy):
                with run.one_at_a_time(self.cfg):
                    pass


class FollowUp(Base):
    def test_same_thread_after_four_business_days(self):
        self.person(); self.draft(); self.go()
        self.draft(step=2)
        self.go(now=NOW + timedelta(days=3))
        self.assertEqual(len(self.sent), 1)
        self.go(now=NOW + timedelta(days=6))  # Monday: 4 business days later
        first, second = self.sent[0][2], self.sent[1][2]
        self.assertEqual(second["In-Reply-To"], first["Message-ID"])
        self.assertEqual(second["Subject"], "Re: " + first["Subject"])

    def test_no_follow_up_after_any_reply_or_stop(self):
        for text in ("Sure, send it", "please remove me"):
            with self.subTest(text):
                self.setUp()
                self.person(); self.draft(); self.go(); self.draft(step=2); self.reply(text)
                self.go(now=NOW + timedelta(days=7))
                self.assertEqual(len(self.sent), 1)

    def test_away_pauses_then_goes(self):
        self.person(); self.draft(); self.go(); self.draft(step=2)
        self.reply("I am out of the office", headers="Auto-Submitted: auto-replied\r\n")
        self.go(now=NOW + timedelta(days=6)); self.go(now=NOW + timedelta(days=8))
        self.assertEqual(len(self.sent), 1)
        self.go(now=NOW + timedelta(days=17))
        self.assertEqual(len(self.sent), 2)

    def test_stays_with_the_same_mailbox(self):
        box = settings()["mailboxes"][0]
        self.setup_config(mailboxes=[box, {**box, "email": "sam@other.test"}])
        self.person(); self.draft(); self.go(); self.draft(step=2); self.go(now=NOW + timedelta(days=7))
        self.assertEqual({s[0] for s in self.sent}, {"sam@send.test"})


class Failures(Base):
    def test_nothing_sends_when_reading_fails(self):
        self.person(); self.draft()
        def refuse(box): raise OSError("down")
        for bad in (refuse, lambda box: FakeIMAP([b"x"], fail_fetch=True)):
            out = self.go(imap=bad)
            self.assertEqual(self.sent, [])
            self.assertIn("could not be read", out["why"][0])

    def test_one_bad_mailbox_stops_them_all(self):
        box = settings()["mailboxes"][0]
        self.setup_config(mailboxes=[box, {**box, "email": "sam@other.test"}])
        self.person(); self.draft()
        def second_fails(b):
            if b["email"] == "sam@other.test":
                raise OSError
            return FakeIMAP([])
        self.go(imap=second_fails)
        self.assertEqual(self.sent, [])

    def test_unsubscribe_page_down_or_strange(self):
        self.person(); self.draft()
        def down(cfg): raise urllib.error.URLError("no")
        self.go(fetch=down)
        self.assertEqual(self.sent, [])

    def test_missing_shared_list(self):
        self.person(); self.draft(); self.cfg.d["dnc_files"] = ["missing.csv"]
        self.assertIn("do-not-contact file", self.go()["why"][0])
        self.assertEqual(self.sent, [])

    def test_connection_lost_while_sending_is_never_sent_again(self):
        self.person(); did = self.draft()
        self.go(fail=smtplib.SMTPServerDisconnected("lost")); self.go(); self.go()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.con.execute("SELECT status FROM drafts WHERE id=?", (did,)).fetchone()[0], "unknown")

    def test_crash_in_the_middle(self):
        self.person(); did = self.draft()
        self.con.execute("UPDATE drafts SET status='sending', sent_at=? WHERE id=?", (db.iso(NOW), did))
        self.go()
        self.assertEqual(self.sent, [])

    def test_try_later_three_times(self):
        self.person(); did = self.draft()
        busy = smtplib.SMTPRecipientsRefused({"pat@realty.test": (450, b"busy")})
        for _ in range(3):
            self.go(fail=busy)
        self.assertEqual(self.con.execute("SELECT status FROM drafts WHERE id=?", (did,)).fetchone()[0], "failed")

    def test_refused_address_is_blocked(self):
        cid = self.person(); self.draft()
        self.go(fail=smtplib.SMTPRecipientsRefused({"pat@realty.test": (550, b"no such user")}))
        self.assertEqual(self.status(cid), "bounced")
        self.assertTrue(people.is_blocked(self.con, "pat@realty.test"))

    def test_company_refusal_stops_everything(self):
        self.person(); self.draft()
        self.go(fail=smtplib.SMTPDataError(554, b"policy"))
        self.assertIn("refused", db.get_state(self.con, "halt"))


class Reading(Base):
    def kind(self, text, **k):
        self.mail.clear(); self.reply(text, thread=False, **k)
        import email, email.policy
        return inbox.classify(email.message_from_bytes(self.mail[0], policy=email.policy.default))[0]

    def test_stops(self):
        for text in ("STOP", "Unsubscribe", "No.", "please take me off your list", "Lose my email.", "Kindly refrain from any further correspondence.",
                     "Appreciate the note, but I'd rather not receive these.", "Don't email me again", "opt me out", "Reported.", "This is spam."):
            self.assertEqual(self.kind(text), "stop", text)

    def test_spanish(self):
        for text in ("No me escribas m\u00e1s", "Baja", "Por favor dame de baja", "No quiero recibir estos correos", "Qu\u00edtame de la lista", "No, gracias", "Dejen de enviar esto", "S\u00e1came de la lista",
                     "No env\u00eden m\u00e1s correos", "No me vuelvan a escribir", "Elimina mi correo", "Cancelar suscripci\u00f3n", "No me molesten m\u00e1s", "Remove us from your list"):
            self.assertEqual(self.kind(text, headers="Content-Type: text/plain; charset=utf-8\r\n"), "stop", text)
        for text in ("S\u00ed, env\u00edamelo", "Me interesa, no me llamo Pat pero mando el correo", "El precio es m\u00e1s bajo?",
                     "No me enviaste el enlace, \u00bfme lo mandas?", "No me contact\u00f3 nadie", "Qu\u00edtame una duda", "No quiero m\u00e1s demoras"):
            self.assertEqual(self.kind(text, headers="Content-Type: text/plain; charset=utf-8\r\n"), "reply", text)

    def test_folder_names(self):
        class Box:
            def list(self): return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\Junk) "/" "Junk Email"', b'() "." Spam']
            def logout(self): pass
        self.assertEqual(inbox.folder_names({}, lambda b: Box()), ["INBOX", "Junk Email", "Spam"])

    def test_not_stops(self):
        for text in ("Stop by my inbox anytime with that blueprint, I want it.", "Sure, send it over.", "I can't stop losing track of who I owe a reply. Yes please.",
                     "Not right now, maybe in March."):
            self.assertEqual(self.kind(text), "reply", text)

    def test_quoted_footer_is_not_a_stop(self):
        self.assertEqual(self.kind("Yes please\r\n\r\nOn Tue, Feb 9, 2027 at 10:00 AM Sam <sam@send.test> wrote:\r\n> Reply stop and I will not email you again."), "reply")
        self.assertEqual(self.kind("Yes please\r\n\r\nOn Tue, Feb 9, 2027 at 10:00 AM Sam Lee\r\n<sam@send.test> wrote:\r\n\r\nReply stop, or unsubscribe"), "reply")

    def test_html_reply(self):
        html = "<div>Yes, send it</div><blockquote>Reply stop, unsubscribe</blockquote>"
        self.assertEqual(self.kind(html, headers="Content-Type: text/html\r\n"), "reply")
        self.assertEqual(self.kind("<p>please <b>remove me</b></p>", headers="Content-Type: text/html\r\n"), "stop")

    def test_stop_from_another_address_in_the_thread(self):
        self.person(); self.draft(); self.go()
        self.reply("remove me", frm="assistant@realty.test"); self.go()
        self.assertTrue(people.is_blocked(self.con, "pat@realty.test") and people.is_blocked(self.con, "assistant@realty.test"))

    def test_hard_and_soft_bounce(self):
        cid = self.person(); self.draft(); self.go()
        self.mail.append(BOUNCE.format(n=1, to="pat@realty.test", action="delayed", code="4.4.1").encode()); self.go()
        self.assertEqual(self.status(cid), "active")
        self.mail.append(BOUNCE.format(n=2, to="pat@realty.test", action="failed", code="5.1.1").encode()); self.go()
        self.assertEqual(self.status(cid), "bounced")

    def test_six_bounces_stop_everything_and_resume_clears(self):
        self.six_sent()
        for i in range(6):
            self.mail.append(BOUNCE.format(n=i, to=f"p{i}@firm{i}.test", action="failed", code="5.1.1").encode())
        self.person(); self.draft(); self.go(now=NOW + timedelta(days=1))
        self.assertEqual(len(self.sent), 6)
        self.assertIn("bounced", db.get_state(self.con, "halt"))
        with contextlib.redirect_stdout(io.StringIO()):
            cli.command(cli.parser().parse_args(["resume", "--fixed", "list"]), self.cfg, self.con, NOW)
        self.go(now=NOW + timedelta(days=1, minutes=1))
        self.assertEqual(len(self.sent), 7)

    def six_sent(self):
        self.cfg.d["ramp"] = [[0, 50]]
        for i in range(6):
            self.person(f"p{i}@firm{i}.test"); self.draft(f"p{i}@firm{i}.test")
        for i in range(6):
            self.go(now=NOW + timedelta(minutes=i))
        self.assertEqual(len(self.sent), 6)

    def test_fake_bounces_and_complaints_do_not_stop_us(self):
        for i in range(9):
            self.mail.append(BOUNCE.format(n=i, to=f"x{i}@a.test", action="failed", code="5.1.1").encode())
        self.person(); self.draft(); self.go()
        self.assertEqual(len(self.sent), 1)

    def test_two_complaints(self):
        self.six_sent()
        for i in range(2):
            self.mail.append(f"From: fbl@isp.test\r\nMessage-ID: <c{i}@isp.test>\r\nMIME-Version: 1.0\r\nContent-Type: multipart/report; report-type=feedback-report; boundary=y\r\n\r\n--y\r\nContent-Type: text/plain\r\n\r\nabuse {self.sent[i][2]['Message-ID']}\r\n--y--\r\n".encode())
        self.go()
        self.assertIn("spam", db.get_state(self.con, "halt"))

    def test_email_after_a_stop_is_caught(self):
        self.person(); self.draft(); self.go()
        self.con.execute("INSERT INTO blocked VALUES('email','pat@realty.test','x',?)", (db.iso(NOW - timedelta(days=1)),))
        self.go(now=NOW + timedelta(minutes=1))
        self.assertIn("asked to stop", db.get_state(self.con, "halt"))

    def test_same_mail_is_counted_once_even_if_the_server_renumbers(self):
        self.person(); self.draft(); self.go(); self.reply("Sure, send it")
        self.go(); self.go(imap=lambda box: FakeIMAP(self.mail, validity="2"))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM inbound").fetchone()[0], 1)

    def test_normal_mail_and_newsletters_are_left_alone(self):
        self.reply("Lunch Friday?", frm="friend@x.test", thread=False)
        self.reply("News. Unsubscribe here", frm="news@x.test", headers="List-Unsubscribe: <https://x.test>\r\n", thread=False)
        self.go()
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM inbound").fetchone()[0], 0)
        self.assertFalse(people.is_blocked(self.con, "news@x.test"))

    def test_unsubscribe_link(self):
        cid = self.person(); self.draft(); self.go()
        self.unsubs = [self.con.execute("SELECT unsub_id FROM contacts").fetchone()[0], "f" * 24]
        self.go()
        self.assertEqual(self.status(cid), "stopped")

    def test_model_can_only_add_a_stop(self):
        self.person(); self.draft(); self.go(); self.reply("Oh wonderful, another AI email. Let this be the last one."); self.go()
        self.assertEqual(inbox.sort_replies(self.con, self.cfg, NOW, lambda m, t: "stop"), {"stop": 1})
        self.assertTrue(people.is_blocked(self.con, "pat@realty.test"))


class FoundInReview(Base):
    """Each of these broke an earlier version."""

    def start(self):
        self.setUp()
        cid = self.person(); self.draft(); self.go(); self.draft(step=2)
        return cid

    def later(self, days=20):
        self.go(now=NOW + timedelta(days=days))
        return len(self.sent)

    def test_strange_answer_from_the_server_is_never_sent_again(self):
        self.person(); did = self.draft()
        self.go(fail=smtplib.SMTPDataError(-1, b"??")); self.go(); self.go()
        self.assertEqual((self.sent, self.con.execute("SELECT status FROM drafts WHERE id=?", (did,)).fetchone()[0]), ([], "unknown"))

    def test_stop_beats_away(self):
        for text, head in (("Sorry, I was on vacation. Not interested, thanks.", ""), ("Please unsubscribe me", "Auto-Submitted: auto-replied\r\n"),
                           ("Please remove me from your list", "X-Autoreply: yes\r\n")):
            with self.subTest(text):
                self.start(); self.reply(text, headers=head); self.go()
                self.assertEqual(self.later(), 1)

    def test_plain_bounce_and_expired_bounce(self):
        cid = self.start()
        mid = self.sent[0][2]["Message-ID"]
        self.mail.append(f"From: MAILER-DAEMON@mx.test\r\nSubject: failure notice\r\nMessage-ID: <q@mx.test>\r\n\r\nSorry, no mailbox here.\r\n--- Below\r\nMessage-ID: {mid}\r\n".encode()); self.go()
        self.assertEqual(self.status(cid), "bounced")
        cid = self.start()
        self.mail.append(BOUNCE.format(n=1, to="pat@realty.test", action="failed", code="4.4.7").encode()); self.go()
        self.assertEqual(self.status(cid), "bounced")

    def test_slow_reading_checks_the_time_again(self):
        self.person(); self.draft()
        times = iter([NOW] + [NOW + timedelta(hours=9)] * 5)
        run.run_once(self.con, self.cfg, lambda: next(times), True, lambda b: FakeIMAP([]), lambda b: FakeSMTP(self.sent), lambda c: [])
        self.assertEqual(self.sent, [])

    def test_changed_footer_goes_back_to_the_page(self):
        self.person(); did = self.draft()
        self.cfg.d["sender"]["postal_address"] = "2 Other St, Miami, FL"
        self.go()
        self.assertEqual((self.sent, self.con.execute("SELECT status FROM drafts WHERE id=?", (did,)).fetchone()[0]), ([], "draft"))

    def test_shared_list_shapes(self):
        path = self.root / "s.csv"
        good = {"email;why\npat@realty.test;x\n": {("email", "pat@realty.test")}, "realty.test\n": {("domain", "realty.test")}, "email\n": set(),
                "Pat <pat@realty.test>\nmailto:z@y.test\n": {("email", "pat@realty.test"), ("email", "z@y.test")}}
        for text, want in good.items():
            path.write_text(text)
            self.assertEqual(people.read_dnc_file(path), want, text)
        for text in ("", "email\nnot sure\n", "email\ngmail.com\n", "a@b.test\n???\n", "pat@@realty.test\na@b.test\n", "email,domain\npat@@realty.test,b.test\n"):
            path.write_text(text)
            with self.assertRaises(people.ListError, msg=text):
                people.read_dnc_file(path)

    def test_block_command_with_a_bare_domain(self):
        cid = self.person()
        with contextlib.redirect_stdout(io.StringIO()):
            cli.command(cli.parser().parse_args(["block", "realty.test"]), self.cfg, self.con, NOW)
        self.assertEqual(self.status(cid), "stopped")

    def test_our_own_sent_folder_is_not_a_reply(self):
        cid = self.start()
        self.mail.append(self.sent[0][2].as_bytes()); self.go()
        self.assertEqual((self.status(cid), self.con.execute("SELECT COUNT(*) FROM inbound").fetchone()[0]), ("active", 0))

    def test_server_without_numbering(self):
        self.person(); self.draft()
        box = FakeIMAP([]); box.response = lambda name: (name, [None])
        self.go(imap=lambda b: box)
        self.assertEqual(self.sent, [])

    def test_search_answer_in_several_lines(self):
        cid = self.start()
        self.reply("hello there"); self.reply("unsubscribe")
        box = FakeIMAP(self.mail); plain = box.uid
        box.uid = lambda c, *a: ("OK", [b"1", b"2"]) if c == "SEARCH" else plain(c, *a)
        self.go(imap=lambda b: box)
        self.assertEqual(self.status(cid), "stopped")

    def test_stop_link_mailed_from_another_address(self):
        cid = self.start()
        uid = self.con.execute("SELECT unsub_id FROM contacts").fetchone()[0]
        self.assertIn(f"subject=stop%20{uid}", self.sent[0][2]["List-Unsubscribe"])
        self.mail.append(f"From: alias@home.test\r\nSubject: stop {uid}\r\nMessage-ID: <z@h.test>\r\n\r\n\r\n".encode()); self.go()
        self.assertEqual(self.status(cid), "stopped")

    def test_broken_email_does_not_hide_the_stop_behind_it(self):
        bad = [b"From: " + b"(" * 3000 + b"\r\nMessage-ID: <>\r\n\r\nhi\r\n",
               b"From: MAILER-DAEMON@x.test\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=nope\r\n\r\n\xff\r\n",
               b"".join(b"Content-Type: multipart/mixed; boundary=b%d\r\n\r\n--b%d\r\n" % (i, i) for i in range(1500)), b"", b"\x00\xff"]
        for raw in bad:
            with self.subTest(raw[:30]):
                cid = self.start()
                self.mail.append(raw); self.reply("unsubscribe"); out = self.go()
                self.assertEqual(self.status(cid), "stopped", out)

    def test_huge_blank_emails_are_quick(self):
        for text in ("\n" * 400_000, " " * 400_000, "<div " * 100_000, "<" * 400_000, "no " * 100_000):
            for head in ("", "Content-Type: text/html\r\n"):
                began = time.time()
                self.mail.clear(); self.reply(text, headers=head, thread=False); self.go()
                self.assertLess(time.time() - began, 3, text[:5])

    def test_password_pasted_as_a_name_is_not_repeated(self):
        with self.assertRaises(ConfigError) as caught:
            Config(settings(mailboxes=[{**settings()["mailboxes"][0], "password_env": "hunter2-Secret"}]), self.root)
        self.assertNotIn("hunter2", str(caught.exception))

    def test_strange_unsubscribe_answers(self):
        for body in (b"[]", b"{}", b'{"ok":true}', b"<html>"):
            class R(io.BytesIO):
                pass
            old, run.OPENER = run.OPENER, type("O", (), {"open": lambda self, req, timeout: R(body)})()
            try:
                with self.assertRaises(Exception):
                    run.fetch_unsubs(self.cfg)
            finally:
                run.OPENER = old

    def test_stop_with_a_broken_sender_name(self):
        cid = self.start()
        self.mail.append(b"From: =?utf-8?b?!!!?= =?x?q?\xff?= <<pat@realty.test>\r\nSubject: hi\r\nMessage-ID: <n@r.test>\r\n\r\nremove me\r\n")
        self.mail.append(b"Subject: hi\r\nX-Sender: pat@realty.test\r\nMessage-ID: <n2@r.test>\r\n\r\nremove me\r\n"); self.go()
        self.assertEqual(self.status(cid), "stopped")

    def test_complaint_with_only_our_unsubscribe_id(self):
        cid = self.start()
        uid = self.con.execute("SELECT unsub_id FROM contacts").fetchone()[0]
        self.mail.append(f"From: fbl@isp.test\r\nMessage-ID: <c@isp.test>\r\nMIME-Version: 1.0\r\nContent-Type: multipart/report; report-type=feedback-report; boundary=y\r\n\r\n--y\r\nContent-Type: message/rfc822-headers\r\n\r\nTo: hidden\r\nList-Unsubscribe: <https://stop.test/u/{uid}.aa>\r\n\r\n--y--\r\n".encode()); self.go()
        self.assertEqual(self.status(cid), "stopped")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM events WHERE kind='complaint'").fetchone()[0], 1)

    def test_bounce_in_base64(self):
        cid = self.start()
        body = base64.encodebytes(b"No such user: pat@realty.test. Status 5.1.1").decode()
        self.mail.append(f"From: postmaster@mx.test\r\nSubject: failed\r\nMessage-ID: <e@mx.test>\r\nMIME-Version: 1.0\r\nContent-Type: text/plain\r\nContent-Transfer-Encoding: base64\r\n\r\n{body}\r\n".encode()); self.go()
        self.assertEqual(self.status(cid), "bounced")

    def test_computer_slept_after_reading(self):
        self.person(); self.draft()
        times = iter([NOW] + [NOW + timedelta(days=1)] * 5)
        out = run.run_once(self.con, self.cfg, lambda: next(times), True, lambda b: FakeIMAP([]), lambda b: FakeSMTP(self.sent), lambda c: [])
        self.assertEqual(self.sent, [])
        self.assertIn("reads again", out["why"][0])

    def test_reply_with_a_character_that_cannot_be_saved(self):
        cid = self.start()
        self.mail.append(b"From: pat@realty.test\r\nMessage-ID: <u@r.test>\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-7\r\n\r\nhi +2AA- there\r\n")
        out = self.go()
        self.assertEqual((self.status(cid), out["why"]), ("replied", ["nothing ready"]))

    def test_take_back(self):
        self.person(); did = self.draft()
        self.assertIn("Taken back", review.act(self.con, self.cfg, {"id": [str(did)], "do": ["back"]}, NOW))
        self.go()
        self.assertEqual(self.sent, [])

    def test_later_pause_is_kept(self):
        cid = self.start()
        self.reply("Back soon", headers="Auto-Submitted: auto-replied\r\n"); self.go()
        self.mail.append(BOUNCE.format(n=1, to="pat@realty.test", action="delayed", code="4.4.1").encode()); self.go()
        self.assertEqual(self.con.execute("SELECT paused_until FROM contacts WHERE id=?", (cid,)).fetchone()[0], db.iso(NOW + timedelta(days=10)))

    def test_no_control_codes_on_the_screen(self):
        self.assertEqual(cli.clean("a\x1b]52;c;x\x07b\n"), "a]52;c;xb\n")

    def test_clock_change_day(self):
        self.cfg.d["ramp"] = [[0, 50]]
        from datetime import datetime, timezone
        start, end = run.local_day(self.cfg, datetime(2027, 3, 14, 16, tzinfo=timezone.utc))
        self.assertEqual((start, end), ("2027-03-14T05:00:00Z", "2027-03-15T04:00:00Z"))


class Lists(Base):
    def test_import_never_brings_back_a_blocked_person(self):
        people.block(self.con, NOW, "@realty.test", "asked", "domain", self.cfg)
        path = self.root / "l.csv"; path.write_text("Email,First Name\nPAT@Mail.Realty.test,Pat\nnot-an-email,X\nabuse@a.test,Y\nok@a.test,Z\nOK@a.test,Z\n")
        self.assertEqual(people.import_contacts(self.con, path, "t", NOW), {"added": 1, "already there": 1, "blocked": 1, "bad address": 2})

    def test_shared_list_both_ways(self):
        shared = self.root / "shared.csv"; shared.write_text("email,why\nPat@Realty.test,bot stop\n@bad.test,\n")
        self.cfg.d["dnc_files"] = ["shared.csv"]
        self.person(); self.draft(); self.go()
        self.assertEqual(self.sent, [])
        rows = list(csv.reader((self.cfg.data_dir / "do-not-contact.csv").read_text().splitlines()))
        self.assertEqual({r[0] for r in rows[1:]}, {"pat@realty.test", "bad.test"})

    def test_instantly_export_hands_people_over(self):
        self.instantly()
        self.person(); self.draft(); self.person("z@z.test"); self.draft("z@z.test"); people.block(self.con, NOW, "z@z.test", "x")
        out = self.root / "i.csv"
        self.assertEqual(report.export_instantly(self.con, self.cfg, out, NOW)["written"], 1)
        self.go()
        self.assertEqual(self.sent, [])

    def test_instantly_export_carries_the_follow_up(self):
        self.instantly()
        self.person(); self.draft(); self.draft(step=2, body="Last one from me. A tip: ask who is waiting on you.")
        out = self.root / "i.csv"
        self.assertEqual(report.export_instantly(self.con, self.cfg, out, NOW), {"written": 1, "with_follow_up": 1, "left_out": 0})
        self.assertIn("Last one from me", out.read_text())
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM drafts WHERE status='approved'").fetchone()[0], 0)

    def test_instantly_export_leaves_out_what_our_sender_would_refuse(self):
        self.instantly()
        out = self.root / "i.csv"
        self.person(); self.draft(); self.draft(step=2, approve=False)
        self.assertEqual(report.export_instantly(self.con, self.cfg, out, NOW)["left_out"], 1)  # follow-up not approved
        self.con.execute("DELETE FROM drafts WHERE step=2"); out = self.root / "i2.csv"
        self.assertEqual(report.export_instantly(self.con, self.cfg, out, NOW + timedelta(days=31))["left_out"], 1)  # old check
        self.con.execute("UPDATE drafts SET body='changed'"); out = self.root / "i3.csv"
        self.assertEqual(report.export_instantly(self.con, self.cfg, out, NOW)["left_out"], 1)  # not the approved text

    def test_stops_are_pulled_in_before_people_are_handed_over(self):
        self.instantly()
        cid = self.person(); self.draft()
        uid = self.con.execute("SELECT unsub_id FROM contacts WHERE id=?", (cid,)).fetchone()[0]
        run.pull_stops(self.con, self.cfg, NOW, fetch=lambda cfg: [uid])
        self.assertEqual(report.export_instantly(self.con, self.cfg, self.root / "i.csv", NOW)["written"], 0)
        with self.assertRaises(ConfigError):
            run.pull_stops(self.con, self.cfg, NOW, fetch=lambda cfg: 1 / 0)

    def test_a_stop_holds_the_whole_company(self):
        self.instantly()
        self.person(); self.person("kim@realty.test"); self.draft(); self.go(); self.draft("kim@realty.test")
        self.reply("Do not contact anyone at our company"); self.go(NOW + timedelta(hours=1))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(report.export_instantly(self.con, self.cfg, self.root / "i.csv", NOW)["written"], 0)

    def test_coworker_who_says_stop_is_blocked_too(self):
        self.person(); self.draft(); self.go()
        self.reply("Pat no longer works here. Remove me from your list.", frm="kim@realty.test"); self.go()
        self.assertTrue(people.is_blocked(self.con, "kim@realty.test") and people.is_blocked(self.con, "pat@realty.test"))

    def test_export_never_overwrites_or_changes_text(self):
        self.instantly()
        out = self.root / "i.csv"; out.write_text("old list")
        with self.assertRaises(ConfigError):
            report.export_instantly(self.con, self.cfg, out, NOW)
        self.assertEqual(out.read_text(), "old list")
        self.person(); self.draft(); self.con.execute("UPDATE contacts SET company='+1 Realty'")
        self.assertEqual(report.export_instantly(self.con, self.cfg, self.root / "i2.csv", NOW)["written"], 0)

    def test_nothing_ready_says_why(self):
        self.person(); self.draft(); self.con.execute("UPDATE contacts SET check_result=NULL")
        self.assertIn("1 approved, waiting: the address was not checked", run.waiting(self.con, self.cfg, NOW))

    def test_follow_up_is_short(self):
        self.assertTrue(drafts.problems("hi", "word " * 61, 2, 120))
        self.assertEqual(drafts.problems("hi", "word " * 61, 1, 120), [])

    def test_new_unsubscribe_page_needs_a_new_yes(self):
        self.person(); self.draft()
        self.cfg["unsubscribe"]["url"] = "https://other.test"
        self.go()
        self.assertEqual(self.sent, [])

    def test_draft_rules(self):
        bad = [("Re: hello", BODY), ("hi", "See https://x.test"), ("hi", "Hi {{first}}"), ("hi", "Hi [NAME]"), ("hi", "a \u2014 b"), ("hi\nBcc: x@x.test", BODY), ("hi", "word " * 121), ("", BODY)]
        for subject, body in bad:
            self.assertTrue(drafts.problems(subject, body, 1, 120), subject)
        self.assertEqual(drafts.problems("your doral office", BODY, 1, 120), [])

    def test_never_volunteers_missing_proof(self):
        for bad in ("No customer stories yet.", "We don\u2019t have any case studies.", "I do not have results yet", "no case study yet",
                    "We have no clients yet", "I'm just getting this off the ground"):
            self.assertTrue(drafts.problems("hi", bad, 1, 120), bad)
        for fine in ("Your listing has no reviews from this year.", "Nothing sends without your yes.", "No sign-up needed.", "Do clients wait on you?"):
            self.assertEqual(drafts.problems("hi", fine, 1, 120), [], fine)


class Training(Base):
    def test_tags_are_true(self):
        self.person(); self.draft(author="claude"); self.go(); self.reply("Sure, send it"); self.go()
        self.con.execute("UPDATE inbound SET label='interested', label_by='gpt-oss:20b'")
        recs = {r["task"]: r for r in report.training_records(self.con, self.cfg)}
        self.assertEqual([p["author"] for p in recs["reply-sort"]["parts"]], ["customer", "open_model"])
        self.assertEqual(recs["reply-sort"]["parts"][1]["detail"], "gpt-oss:20b")
        self.assertEqual(recs["email-write"]["parts"][1]["author"], "claude")
        self.assertFalse(recs["reply-sort"]["private_removed"])
        self.assertNotIn("pat@", recs["reply-sort"]["id"])


class ReviewPage(Base):
    def setUp(self):
        super().setUp()
        self.person(); self.did = self.draft(approve=False, body=BODY + " <script>alert(1)</script>")
        self.server, self.url = review.make_server(self.cfg, 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close); self.addCleanup(self.server.shutdown)

    def post(self, headers=None, **form):
        row = drafts._get(self.con, self.did)
        base = {"id": self.did, "seen": drafts.approval_hash(self.con, self.cfg, self.did), "subject": row["subject"], "body": row["body"], "do": "approve"}
        req = urllib.request.Request(self.url + "act", urllib.parse.urlencode({**base, **form}).encode(), headers or {})
        return urllib.request.urlopen(req).read().decode()

    def state(self):
        return self.con.execute("SELECT status FROM drafts").fetchone()[0]

    def test_shows_escaped_text_and_approves(self):
        text = urllib.request.urlopen(self.url).read().decode()
        self.assertNotIn("<script>alert", text)
        self.assertIn("Approved.", self.post())
        self.go()
        self.assertEqual(len(self.sent), 1)

    def test_wrong_key_host_or_site(self):
        port = self.server.server_port
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/guess/")
        for headers in ({"Host": "evil.test"}, {"Origin": "https://evil.test"}):
            with self.assertRaises(urllib.error.HTTPError):
                self.post(headers)
        self.assertEqual(self.state(), "draft")

    def test_changed_after_opening(self):
        self.assertIn("changed after", self.post(seen="old"))
        self.assertEqual(self.state(), "draft")

    def test_skip(self):
        self.post(do="skip")
        self.assertEqual(self.state(), "rejected")


class RealWire(Base):
    """A real SMTP conversation with a tiny server on this computer."""

    def test_over_a_socket(self):
        got = []

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                say = lambda s: self.wfile.write((s + "\r\n").encode())
                say("220 hi")
                while True:
                    line = self.rfile.readline().decode().strip()
                    word = line[:4].upper()
                    if word == "DATA":
                        say("354 go"); data = b""
                        while not data.endswith(b"\r\n.\r\n"):
                            data += self.rfile.readline()
                        got.append(data); say("250 ok")
                    elif word == "QUIT" or not line:
                        say("221 bye"); return
                    else:
                        say("250 ok")
        server = socketserver.TCPServer(("127.0.0.1", 0), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        box = {**settings()["mailboxes"][0], "smtp": {"host": "127.0.0.1", "port": server.server_address[1], "security": "none"}}
        self.setup_config(mailboxes=[box])
        self.person(); self.draft()
        out = run.run_once(self.con, self.cfg, NOW, True, lambda b: FakeIMAP([]), run.open_smtp, lambda c: [])
        self.assertEqual(out["sent"], 1)
        self.assertIn(b"List-Unsubscribe-Post: List-Unsubscribe=One-Click", got[0])

    def test_no_plain_text_login_to_a_real_host(self):
        with self.assertRaises(ConfigError):
            Config(settings(mailboxes=[{**settings()["mailboxes"][0], "smtp": {"host": "smtp.x.test", "port": 25, "security": "none"}}]), self.root)


class EnvFile(unittest.TestCase):
    def test_reads_env_but_the_computer_wins(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, ".env").write_text("# note\nT_ONE_X='abc=1'\nT_TWO_X=from-file\nT_EMPTY_X=\nbad name=1\n")
            os.environ["T_TWO_X"] = "from-computer"
            load_env_file(Path(d))
            self.assertEqual((os.environ.pop("T_ONE_X"), os.environ.pop("T_TWO_X"), os.environ.get("T_EMPTY_X")), ("abc=1", "from-computer", None))


class Domain(unittest.TestCase):
    def test_records(self):
        zone = {("a.test", "TXT"): ["v=spf1 include:x -all"], ("a.test", "MX"): ["10 mx"], ("_dmarc.a.test", "TXT"): ["v=DMARC1; p=none"], ("k._domainkey.a.test", "TXT"): ["v=DKIM1; p=" + "A" * 40]}
        dig = lambda name, kind: zone.get((name, kind), [])
        self.assertTrue(all(ok for _, ok, _ in report.check_domain("a.test", "k", dig)))
        zone[("a.test", "TXT")].append("v=spf1 -all")
        self.assertFalse(report.check_domain("a.test", "k", dig)[1][1])


if __name__ == "__main__":
    unittest.main()
