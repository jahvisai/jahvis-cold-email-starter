"""Checks on the whole batch, on answers, on blanks, on review pages and on results. All people are made up."""
import json
import random
import re

from coldmail import db, drafts, people, quality, report, review
from coldmail.config import ConfigError

from .helpers import NOW, Base

NAMES = ["Ana Diaz", "Bo Chen", "Cy Ortiz", "Dee Park", "Eva Stone", "Flo Webb", "Gus Lane", "Hal Reed", "Ivy Moss", "Jo Kern"]
OPEN = ["Your team page lists {n} agents in {c}.", "Saw the Saturday tour you posted for Elm Street.", "Two of your listings sit next to the new school.", "You wrote that weekends are your busiest days.",
        "The county file shows your office moved to Oak Avenue.", "Your site offers a home value form.", "Your newest review thanks you for a quick answer.", "You run the front desk and the listings yourself.",
        "Your page asks buyers to call after six.", "Your spring open house list is still online."]
MIDDLE = ["Calls tend to pile up during showings.", "Most questions come in while you drive.", "A form like that needs somebody to answer it.", "Parents ask about it all day.", "People often give up after one ring.",
          "Moves like this leave old numbers around.", "That is hard to keep up in a busy month.", "Small offices often miss the lunch hour.", "Evenings are when patience runs out.", "Old pages still bring in new names."]
ASK = ["Who answers when you are out?", "Want the checklist I made for this?", "Is that a problem for you?", "Should I send a short example?", "Do you already have a fix?",
       "Would a one-page guide help?", "How do you handle it today?", "Is it worth a look?", "Could I show you what I mean?", "Who looks after that form?"]


class Batches(Base):
    def add(self, i, opening, middle, ask, subject):
        first, last = NAMES[i].split()
        who = f"{first.lower()}@firm{i}.test"
        self.person(who)
        self.con.execute("UPDATE contacts SET first_name=?, last_name=?, company=? WHERE email=?", (first, last, f"{last} Homes", who))
        self.draft(who, subject=subject, body=f"Hi {first},\n\n{opening} {middle}\n\n{ask}", approve=False)

    def test_same_lines_with_other_names_are_flagged(self):
        for i in range(10):
            n = NAMES[i].split()[1]
            self.add(i, f"Your site says {n} Homes has {i + 3} agents.", MIDDLE[i], ASK[i], f"{n.lower()} homes lead calls")
        text = " ".join(" ".join(v) for v in quality.flags(self.con).values())
        self.assertIn("10 of 10 emails have almost the same opening", text)
        self.assertIn("same subject", text)
        self.assertNotIn("closing", text)

    def test_ten_different_emails_pass(self):
        for i in range(10):
            self.add(i, OPEN[i].format(n=i + 3, c="Doral"), MIDDLE[i], ASK[i], ["your saturday tours", "calls after six", "oak avenue move", "that value form", "elm street", "weekend questions", "lunch hour calls", "spring list", "school listings", "front desk"][i])
        self.assertEqual(quality.flags(self.con), {})

    def test_three_of_ten_is_the_most(self):
        for shared, flagged in ((3, 0), (4, 4)):
            self.setUp()
            for i in range(10):
                self.add(i, OPEN[i].format(n=4, c="Doral"), MIDDLE[i], ASK[0] if i < shared else ASK[i], f"{OPEN[i].split()[2]} {MIDDLE[i].split()[1]}")
            hits = [k for k, v in quality.flags(self.con).items() if "closing question" in " ".join(v)]
            self.assertEqual(len(hits), flagged)

    def test_follow_up_that_repeats_the_first_email(self):
        self.person(); self.draft(body="Hi Pat,\n\nWho picks up new leads when both offices are out? Want my checklist?")
        self.draft(step=2, body="Hi Pat,\n\nAsking again who picks up new leads when both offices are out.", approve=False)
        self.assertIn("repeats the first email", str(quality.flags(self.con)))

    def test_old_fact_written_as_news(self):
        self.person(); self.draft(body="Hi Pat,\n\nCongrats, you just opened an office in Doral. Who answers there?", approve=False)
        self.con.execute("UPDATE drafts SET fact_kind='standing'")
        self.assertIn("as news", str(quality.flags(self.con)))
        self.con.execute("UPDATE drafts SET fact_kind='signal'")
        self.assertNotIn("as news", str(quality.flags(self.con)))


class DraftRules(Base):
    def load(self, *items):
        path = self.root / "d.json"; path.write_text(json.dumps(list(items)))
        return drafts.import_drafts(self.con, path, NOW, 90, "Sam Lee")

    def item(self, **more):
        return {"email": "pat@realty.test", "step": 1, "subject": "your doral office", "body": "Hi Pat,\n\nWho answers leads there?", "author": "owner", "fact": "Doral office", "fact_url": "https://realty.test/team", **more}

    def test_example_file_loads_with_both_steps(self):
        from pathlib import Path
        self.person("pat@sample-realty.test")
        out = drafts.import_drafts(self.con, Path(__file__).parents[1] / "examples/drafts.example.json", NOW, 90, "Sam Lee")
        self.assertEqual(out["problems"], [])
        self.assertEqual([r["step"] for r in self.con.execute("SELECT step FROM drafts ORDER BY step")], [1, 2])
        self.assertEqual(quality.flags(self.con), {})

    def test_follow_up_is_under_60_words(self):
        self.person(); self.load(self.item())
        for count, ok in ((59, True), (60, False)):
            out = self.load(self.item(step=2, body=" ".join(["word"] * count)))
            self.assertEqual(out["problems"] == [], ok, count)
            self.con.execute("DELETE FROM drafts WHERE step=2")

    def test_name_twice_wrong_subject_and_kind(self):
        self.person()
        for end in ("Sam Lee", "Sam", "Thanks, Sam"):
            self.assertIn("your name", str(self.load(self.item(body=f"Hi Pat,\n\nWho answers?\n\n{end}"))["problems"]))
        self.assertIn("fact_kind", str(self.load(self.item(fact_kind="guess"))["problems"]))
        self.assertEqual(self.load(self.item(fact_kind="standing", pattern="p1"))["problems"], [])
        self.assertIn("repeats the subject", str(self.load(self.item(step=2, subject="something else", body="A tip."))["problems"]))

    def test_more_than_one_in_four_blank(self):
        for i in range(8):
            self.person(f"p{i}@f{i}.test")
        write = [self.item(email=f"p{i}@f{i}.test") for i in range(8)]
        skip = [{"email": f"p{i}@f{i}.test", "skip": "no true fact"} for i in range(8)]
        self.load(*write[:6], *skip[6:])
        self.assertEqual(drafts.too_many_blanks(self.con), [])  # exactly 1 in 4 is fine
        self.con.execute("DELETE FROM drafts"); self.con.execute("DELETE FROM blanks")
        self.load(*write[:5], *skip[5:])
        self.assertIn("3 of 8", drafts.too_many_blanks(self.con)[0])
        self.assertIn("3 of 8", review.page(self.con, self.cfg, "k"))
        self.load(self.item(email="p5@f5.test", fact_kind="segment"))  # the second pass found something true
        self.assertEqual(drafts.too_many_blanks(self.con), [])


class ReviewPages(Base):
    def test_every_draft_can_be_reached(self):
        for i in range(60):
            self.person(f"p{i}@f{i}.test"); self.draft(f"p{i}@f{i}.test", approve=False)
        seen = set()
        for n in (1, 2, 3):
            seen |= set(re.findall(r"p\d+@f\d+\.test", review.page(self.con, self.cfg, "k", number=n)))
        self.assertEqual(len(seen), 60)
        self.assertIn("?page=3", review.page(self.con, self.cfg, "k"))
        self.assertEqual(review.page(self.con, self.cfg, "k", number=99), review.page(self.con, self.cfg, "k", number=3))
        self.assertEqual([review.page_number({"page": [v]}) for v in ("2", "0", "x", "-1", "")], [2, 1, 1, 1, 1])


class Replies(Base):
    FACTS = "We build phone systems. Price: $500. Book: https://cal.test/sam?x=1 We work with 12 companies."

    def test_good_answers(self):
        for text in ("Yes, it costs $500. Here is my calendar: https://cal.test/sam?x=1.", "Fair question. We don't have case studies yet.", "We work with 12 companies."):
            self.assertEqual(quality.reply_problems(text, self.FACTS), [], text)

    def test_bad_answers(self):
        for text, word in (("", "empty"), ("word " * 81, "over 80"), ("Hi [NAME]", "blank"), ("Price is NEED FACT", "blank"), ("Yes \u2014 sure", "em dash"),
                           ("We helped 300 customers", "300 customers"), ("You get 40% more leads", "40%"), ("I guarantee it", "guarantee"),
                           ("See https://other.test/x", "not in target.md"), ("See https://cal. test/sam", "broken")):
            self.assertIn(word, " ".join(quality.reply_problems(text, self.FACTS)), text)

    def test_the_text_is_never_changed(self):
        text = "Book here: https://cal.test/sam?x=1"
        quality.reply_problems(text, self.FACTS)
        self.assertEqual(text, "Book here: https://cal.test/sam?x=1")


class Results(Base):
    def test_counts_for_each_pattern(self):
        for i, pattern in enumerate(("a", "a", "b")):
            self.person(f"p{i}@f{i}.test"); self.draft(f"p{i}@f{i}.test")
            self.con.execute("UPDATE drafts SET pattern=? WHERE contact_id=(SELECT id FROM contacts WHERE email=?)", (pattern, f"p{i}@f{i}.test"))
        from datetime import timedelta
        for i in range(3):
            self.go(now=NOW + timedelta(minutes=i))
        cid = self.con.execute("SELECT id FROM contacts WHERE email='p0@f0.test'").fetchone()[0]
        db.event(self.con, NOW, "complaint", cid)
        text = report.results(self.con)
        self.assertIn("Everyone: 3 emailed, 3 not bounced", text)
        self.assertRegex(text, r"Pattern a: 2 emailed.*1 complaints\. Too few to judge")
        self.assertRegex(text, r"Pattern b: 1 emailed.*0 complaints")

    def test_left_out_group(self):
        for i in range(20):
            self.person(f"p{i}@f{i}.test"); self.draft(f"p{i}@f{i}.test")
        source = self.con.execute("SELECT source FROM contacts").fetchone()[0]
        self.assertEqual(report.hold_out(self.con, NOW, source, 20, random.Random(1)), (4, 20))
        with self.assertRaises(ConfigError):
            report.hold_out(self.con, NOW, source, 20)
        out = self.con.execute("SELECT COUNT(*) FROM drafts d JOIN contacts c ON c.id=d.contact_id WHERE c.status='holdout' AND d.status='approved'").fetchone()[0]
        self.assertEqual(out, 0)
        self.assertIn("4 people", report.results(self.con))

    def test_not_after_sending_started(self):
        self.person(); self.draft(); self.go()
        source = self.con.execute("SELECT source FROM contacts").fetchone()[0]
        with self.assertRaises(ConfigError):
            report.hold_out(self.con, NOW, source, 20)


class AdvertWords(Base):
    def test_flags(self):
        cases = {"sounds like an advert": ("a", "Act now, please."), 'says "free"': ("free checklist", "Hello there."),
                 "more than 7 sentences": ("a", "One. Two. Three. Four. Five. Six. Seven. Eight.")}
        for i, (want, (subject, body)) in enumerate(cases.items()):
            self.person(f"p{i}@f{i}.test"); self.draft(f"p{i}@f{i}.test", approve=False, subject=subject, body=body)
            number = self.con.execute("SELECT MAX(id) FROM drafts").fetchone()[0]
            with self.subTest(want):
                self.assertIn(want, " ".join(quality.flags(self.con).get(number, [])))
        self.draft("p0@f0.test", step=2, approve=False, subject="a", body="A tip is at https://x.test/tip for you.")
        number = self.con.execute("SELECT MAX(id) FROM drafts").fetchone()[0]
        self.assertIn("has a link", " ".join(quality.flags(self.con)[number]))

    def test_results_by_list(self):
        for i in range(3):
            self.person(f"p{i}@f{i}.test"); self.draft(f"p{i}@f{i}.test")
        self.con.execute("UPDATE drafts SET status='sent'")
        self.con.execute("UPDATE contacts SET source=CASE id WHEN 1 THEN 'dentists' ELSE 'roofers' END")
        text = report.results(self.con)
        self.assertIn("List dentists: 1 emailed", text); self.assertIn("List roofers: 2 emailed", text)
