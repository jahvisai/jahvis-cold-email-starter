"""The approval page. It opens only on this computer, at 127.0.0.1, with a secret in the address."""
from __future__ import annotations

import html
import secrets
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from . import db, drafts, quality
from .message import footer

PAGE = 25
STYLE = """body{font:17px/1.55 system-ui;margin:0;background:#f6f6f4;color:#1c1c1a}main{max-width:760px;margin:auto;padding:28px 18px}
article{background:#fff;border:1px solid #ddd;border-radius:10px;padding:20px;margin:18px 0}label{display:block;font-weight:600;margin:12px 0 4px}
input,textarea{box-sizing:border-box;width:100%;font:inherit;padding:9px;border:1px solid #8a8a85;border-radius:6px}textarea{min-height:190px}
button{font:inherit;padding:10px 16px;border-radius:7px;border:1px solid #333;background:#fff;margin:12px 8px 0 0;cursor:pointer}
button.go{background:#14532d;color:#fff;border-color:#14532d}pre{white-space:pre-wrap;color:#555;font:14px/1.5 system-ui}.note{background:#fff7d6;padding:10px;border-radius:6px}
@media(prefers-color-scheme:dark){body{background:#161615;color:#eee}article{background:#222220;border-color:#444}input,textarea,button{background:#1b1b1a;color:#eee}pre{color:#bbb}.note{background:#4a3f10}button.go{background:#22713f;color:#fff}}"""


def page(con, cfg, key, note="", number=1) -> str:
    e = lambda x: html.escape(str(x or ""), quote=True)
    rows = con.execute("SELECT d.*, c.email, c.first_name, c.last_name, c.company, c.city FROM drafts d JOIN contacts c ON c.id=d.contact_id"
                       " WHERE d.status='draft' ORDER BY d.id LIMIT ? OFFSET ?", (PAGE, PAGE * (number - 1))).fetchall()
    waiting = con.execute("SELECT COUNT(*) FROM drafts WHERE status='draft'").fetchone()[0]
    pages = max(1, -(-waiting // PAGE))
    if number > pages:
        return page(con, cfg, key, note, pages)
    flagged = quality.flags(con)
    links = "".join(f" <b>{n}</b>" if n == number else f" <a href='/{key}/?page={n}'>{n}</a>" for n in range(1, pages + 1))
    nav = f"<p>Page{links}</p>" if pages > 1 else ""
    out = [f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'><title>Emails to approve</title><style>{STYLE}</style><main><h1>{waiting} emails to approve</h1>{nav}",
           "<p>Approve lets the sender mail this exact text, later, inside your daily limit. Skip means it is never sent. To take back an approval, use the button at the bottom of this page before it goes out.</p>"]
    if note:
        out.append(f"<p class=note role=status>{e(note)}</p>")
    for warning in drafts.too_many_blanks(con):
        out.append(f"<p class=note>{e(warning)}</p>")
    mode = cfg.get("unsubscribe", {}).get("mode")
    for r in rows:
        url = r["fact_url"] if str(r["fact_url"] or "").startswith(("https://", "http://")) else ""
        fact = f"<p><b>The fact it uses:</b> {e(r['fact'])}" + (f" <a href='{e(url)}' target=_blank rel='noreferrer noopener'>Check the page</a>" if url else "") + "</p>" if r["fact"] else ""
        digest = drafts.approval_hash(con, cfg, r["id"])
        subject = drafts.final_subject(con, r)
        why = flagged.get(r["id"], [])
        warn = (f"<div class=note><b>Look again:</b><ul>{''.join(f'<li>{e(w)}</li>' for w in why)}</ul>"
                "<label style='font-weight:400'><input type=checkbox name=anyway value=yes style='width:auto'> I read this and want it as it is</label></div>") if why else ""
        lock = "" if r["step"] == 1 else " readonly"
        out.append(f"""<article><h2>{e(r['first_name'])} {e(r['last_name'])}, {e(r['company'])}</h2><p>{e(r['email'])}, {'first email' if r['step'] == 1 else 'follow-up in the same thread'}</p>{fact}
<form method=post action='/{key}/act'><input type=hidden name=id value={r['id']}><input type=hidden name=seen value={digest}><input type=hidden name=page value={number}>{warn}
<label for=s{r['id']}>Subject</label><input id=s{r['id']} name=subject value="{e(subject)}"{lock}><label for=b{r['id']}>Email</label><textarea id=b{r['id']} name=body>{e(r['body'])}</textarea>
<pre>{e(footer(cfg, '(their own unsubscribe link)' if mode == 'link' else None))}</pre>
<button class=go name=do value=approve>Approve this text</button><button name=do value=skip>Skip</button></form></article>""")
    waiting = con.execute("SELECT d.*, c.first_name, c.last_name, c.company FROM drafts d JOIN contacts c ON c.id=d.contact_id"
                          " WHERE d.status='approved' ORDER BY d.approved_at LIMIT 100").fetchall()
    if waiting:
        out.append(f"<h2>{len(waiting)} approved, not sent yet</h2>")
    for r in waiting:
        out.append(f"""<article><h3>{e(r['first_name'])} {e(r['last_name'])}, {e(r['company'])}</h3><pre>{e(drafts.final_subject(con, r))}\n\n{e(r['body'])}</pre>
<form method=post action='/{key}/act'><input type=hidden name=id value={r['id']}><button name=do value=back>Take back the approval</button></form></article>""")
    return "".join(out) + nav + "</main></html>"


def act(con, cfg, form, now) -> str:
    get = lambda k: (form.get(k) or [""])[0]
    try:
        number = int(get("id"))
        if get("do") == "skip":
            drafts.reject(con, number, now)
            return "Skipped. It will not be sent."
        if get("do") == "back":
            drafts.take_back(con, number, now)
            return "Taken back. It is in the list to approve again."
        if get("do") != "approve":
            return "Nothing changed."
        row = drafts._get(con, number)
        if drafts.approval_hash(con, cfg, number) != get("seen"):
            return "That email changed after you opened the page. Read it again below."
        drafts.edit(con, number, get("subject") if row["step"] == 1 else row["subject"], get("body"), now, cfg["max_words"], cfg.get("sender", {}).get("name", ""))
        why = quality.flags(con).get(number)
        if why and get("anyway") != "yes":
            return "Not approved yet: " + "; ".join(why) + ". Change the text, or tick the box to keep it."
        if why:
            db.event(con, now, "flag_overruled", row["contact_id"], "; ".join(why)[:300])
        drafts.approve(con, cfg, number, now)
        return "Approved."
    except (ValueError, drafts.DraftError) as exc:
        return f"Not approved: {exc}"


def page_number(form) -> int:
    value = (form.get("page") or ["1"])[0]
    return max(1, int(value)) if value.isdigit() and len(value) < 6 else 1


def make_server(cfg, port=8765):
    key = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def _allowed(self):
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            mine = f"127.0.0.1:{self.server.server_port}"
            path = urlparse(self.path).path
            return host == mine and origin in (None, "null", f"http://{mine}") and secrets.compare_digest(path.split("/")[1].encode(), key.encode())

        def _send(self, code, text):
            body = text.encode()
            self.send_response(code)
            for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                                ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
                                ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._allowed():
                return self._send(403, "Not allowed")
            con = db.connect(cfg.data_dir)
            self._send(200, page(con, cfg, key, "", page_number(parse_qs(urlparse(self.path).query))))
            con.close()

        def do_POST(self):
            size = int(self.headers.get("Content-Length") or 0)
            if not self._allowed() or not 0 < size <= 100_000:
                return self._send(403, "Not allowed")
            form = parse_qs(self.rfile.read(size).decode("utf-8", "replace"), keep_blank_values=True)
            con = db.connect(cfg.data_dir)
            note = act(con, cfg, form, datetime.now(timezone.utc))
            self._send(200, page(con, cfg, key, note, page_number(form)))
            con.close()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", port), Handler)
    return server, f"http://127.0.0.1:{server.server_port}/{key}/"


def serve(cfg, port=8765, open_browser=True):
    server, url = make_server(cfg, port)
    print("Approval page (this computer only). Press Control+C to close it.\n" + url)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
