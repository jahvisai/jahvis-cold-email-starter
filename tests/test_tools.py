"""The Instantly stop sync and the DNS helper, against made-up servers."""
import json
import urllib.parse

from coldmail import db, dns, instantly, people, run, sync
from coldmail.config import ConfigError
from coldmail.people import ListError

from .helpers import NOW, Base, FakeIMAP


class FakeInstantly:
    def __init__(self, listed=(), unsub=(), bounced=(), size=1):
        self.listed, self.leads, self.size, self.posts = list(listed), {"FILTER_VAL_UNSUBSCRIBED": list(unsub), "FILTER_VAL_BOUNCED": list(bounced)}, size, []

    def __call__(self, cfg, method, path, body=None):
        if path.endswith("bulk-create"):
            self.posts.append(body["bl_values"]); self.listed += body["bl_values"]
            return {"items": [{}], "valid_count": len(body["bl_values"]), "invalid_count": 0}
        if method == "GET":
            rows, after = [{"bl_value": v} for v in self.listed], urllib.parse.parse_qs(path.partition("?")[2]).get("starting_after", ["0"])[0]
        else:
            rows, after = [{"email": v, "status": -2} for v in self.leads[body["filter"]]], body.get("starting_after", "0")
        i = int(after)
        return {"items": rows[i:i + self.size], "next_starting_after": str(i + self.size) if i + self.size < len(rows) else None}


class Instantly(Base):
    def setUp(self):
        super().setUp(); self.instantly("api")

    def test_all_three_systems(self):
        folder = self.root / "shared"; folder.mkdir()
        self.cfg.d["stop_sync"].update(folder=str(folder), others=["bot"])
        sync.publish(folder, "bot", {("email", "from-bot@a.test")}, NOW)
        people.block(self.con, NOW, "ours@b.test", "asked to stop"); people.block(self.con, NOW, "firm.test", "asked", "domain")
        there = FakeInstantly(["old@c.test", "oldfirm.test"], ["gone1@d.test", "gone2@d.test"], ["bad@e.test"])
        go = lambda: sync.sync_all(self.con, self.cfg, NOW, lambda con, cfg, now: instantly.sync(con, cfg, now, there))
        go()
        everyone = {"from-bot@a.test", "ours@b.test", "firm.test", "old@c.test", "oldfirm.test", "gone1@d.test", "gone2@d.test", "bad@e.test"}
        self.assertEqual({v for _, v in sync.exchange(folder, "bot", ["coldmail"], NOW)}, everyone)
        self.assertEqual(set(there.listed), everyone)
        go()
        self.assertEqual(len(there.posts), 1)  # nothing new, so nothing posted twice
        self.assertEqual(len(there.listed), len(everyone))

    def test_any_failure_sends_nothing(self):
        self.person(); self.draft()
        def refused(*a): raise ListError("Instantly could not be read (401)")
        loop = lambda *a: {"items": [], "next_starting_after": "x"}
        half = lambda cfg, m, p, b=None: {"items": [{"id": "1"}]}
        no = lambda cfg, m, p, b=None: {"items": [], "invalid_count": 1}
        people.block(self.con, NOW, "z@z.test", "x")
        for bad in (refused, loop, half, no):
            out = run.run_once(self.con, self.cfg, NOW, True, lambda b: FakeIMAP([]), None, lambda c: [], lambda con, cfg, now: instantly.sync(con, cfg, now, bad))
            self.assertEqual(out["sent"], 0)
            self.assertIn("Instantly", " ".join(out["why"]))


GIVEN = [{"type": "MX", "name": "@", "content": "mx.mail.test", "priority": 10}, {"type": "TXT", "name": "@", "content": "v=spf1 include:mail.test ~all"},
         {"type": "TXT", "name": "s1._domainkey", "content": "v=DKIM1; p=" + "A" * 390}]


class FakeCloudflare:
    def __init__(self, have=()):
        self.have, self.writes = list(have), []

    def __call__(self, method, path, body=None):
        if path.startswith("/zones?"):
            return {"result": [{"id": "z", "name": "send.test"}] if "name=send.test" in path else []}
        if method == "GET":
            page = int(path.rsplit("=", 1)[1])
            return {"result": self.have[page - 1:page], "result_info": {"total_pages": max(1, len(self.have))}}
        self.writes.append((method, body))
        if method == "POST":
            self.have.append({"id": str(len(self.have)), **body})
        else:
            next(r for r in self.have if path.endswith("/" + r["id"])).update(body)
        return {"result": {}}


class Dns(Base):
    def test_shows_first_then_adds_once(self):
        there = FakeCloudflare([{"id": "9", "type": "A", "name": "send.test", "content": "1.2.3.4"}])
        lines = dns.setup("send.test", GIVEN, ["main.test"], "sam@send.test", call=there)
        self.assertEqual((there.writes, len(lines)), ([], 5))
        dns.setup("send.test", GIVEN, ["main.test"], "sam@send.test", True, there)
        self.assertEqual([b["type"] for _, b in there.writes], ["MX", "TXT", "TXT", "TXT"])
        self.assertEqual(dns.plain(there.writes[2][1]["content"]), GIVEN[2]["content"])
        self.assertTrue(all(len(part) <= 255 for part in there.writes[2][1]["content"].split('"')))
        self.assertIn("p=none; rua=mailto:sam@send.test", there.writes[3][1]["content"])
        dns.setup("send.test", GIVEN, ["main.test"], "sam@send.test", True, there)
        self.assertEqual(len(there.writes), 4)

    def test_never_replaces_anything(self):
        for old in ({"type": "TXT", "name": "send.test", "content": '"v=spf1 include:other.test -all"'}, {"type": "MX", "name": "send.test", "content": "mx.other.test", "priority": 1},
                    {"type": "TXT", "name": "_dmarc.send.test", "content": "v=DMARC1; p=reject"}, {"type": "CNAME", "name": "s1._domainkey.send.test", "content": "x.test"}):
            there = FakeCloudflare([{"id": "1", **old}])
            with self.subTest(old), self.assertRaises(ConfigError):
                dns.setup("send.test", GIVEN, [], "", True, there)
            self.assertEqual(there.writes, [])

    def test_main_domain_and_bad_files(self):
        for domain, items in (("main.test", GIVEN), ("mail.main.test", GIVEN), ("send.test", []), ("send.test", GIVEN + [GIVEN[1]]), ("unknown.test", GIVEN),
                              ("send.test", [{"type": "TXT", "name": "@", "content": "p=[THE LONG KEY]"}]), ("send.test", [{"type": "A", "name": "@", "content": "1.1.1.1"}])):
            there = FakeCloudflare()
            with self.subTest(domain), self.assertRaises(ConfigError):
                dns.setup(domain, items, ["main.test"], "", True, there)
            self.assertEqual(there.writes, [])

    def test_dmarc_step(self):
        there = FakeCloudflare([{"id": "7", "type": "TXT", "name": "_dmarc.send.test", "content": '"v=DMARC1; p=none; pct=50; rua=mailto:a@send.test"'}])
        self.assertIn("next: v=DMARC1; p=quarantine; rua=mailto:a@send.test", dns.dmarc("send.test", "quarantine", call=there))
        self.assertEqual(there.writes, [])
        dns.dmarc("send.test", "quarantine", yes=True, call=there)
        self.assertEqual(there.have[0]["content"], '"v=DMARC1; p=quarantine; rua=mailto:a@send.test"')
        with self.assertRaises(ConfigError):
            dns.dmarc("send.test", "quarantine", call=FakeCloudflare())

    def test_typing_mistakes_still_protect_the_main_domain(self):
        for never in ("main.test", ["https://main.test"], ["main.test "], ["@main.test"], ["www.main.test/"], ["Main.Test."], ["not a domain"], [""]):
            there = FakeCloudflare()
            with self.subTest(never), self.assertRaises(ConfigError):
                dns.setup("main.test", GIVEN, never, "", True, there)
            self.assertEqual(there.writes, [])
        with self.assertRaises(ConfigError):
            self.setup_config(never_send_from=["https://send.test"])

    def test_real_records_that_look_odd(self):
        rows = [{"type": "MX", "name": "@", "content": "mail.your-server.de"}, GIVEN[1], {"type": "TXT", "name": "send", "content": "v=spf1 include:x.test -all"}]
        self.assertEqual(len(dns.wanted(rows, "send.test")), 4)
        with self.assertRaises(ConfigError):
            dns.wanted([{"type": "CNAME", "name": "a", "content": "x.test"}, {"type": "TXT", "name": "a", "content": "hi"}], "send.test")
