"""A small page for approvals. It has no login, so keep it on your own network."""
from __future__ import annotations

import hmac
import logging
import secrets
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from .service import Refused

STYLE = """
:root{--bg:#f6f6f4;--card:#fff;--text:#22252a;--soft:#666c75;--line:#dcdeda;--accent:#17695b;--warn:#9a5700}
@media(prefers-color-scheme:dark){:root{--bg:#17191c;--card:#202327;--text:#e7e8e9;--soft:#a0a6ad;--line:#363a40;--accent:#66c5b2;--warn:#e8ad5c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,sans-serif}
main{max-width:60rem;margin:auto;padding:1.5rem 1rem 4rem}h1{font-size:1.5rem;margin:0}h2{font-size:1.15rem;margin:2.2rem 0 .6rem}
p{margin:.3rem 0}.soft{color:var(--soft);font-size:.9rem}.warn{color:var(--warn)}
.notice{border:1px solid var(--line);background:var(--card);padding:.7rem 1rem;border-radius:8px;margin:1rem 0}
ul{list-style:none;margin:0;padding:0;border:1px solid var(--line);border-radius:8px;background:var(--card)}
li{padding:.7rem 1rem;border-top:1px solid var(--line);overflow-wrap:anywhere}li:first-child{border:0}
label.row{display:flex;gap:.8rem;cursor:pointer}input[type=checkbox]{width:1.2rem;height:1.2rem;flex:none;margin-top:.2rem;accent-color:var(--accent)}
input[type=text]{flex:1 1 16rem;min-width:0;font:inherit;padding:.45rem .6rem;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:inherit}
button{font:inherit;padding:.45rem .9rem;border-radius:6px;border:1px solid var(--accent);background:transparent;color:var(--accent);cursor:pointer}
button.main{background:var(--accent);color:var(--card)}button:disabled{opacity:.45;cursor:default}
.actions{display:flex;flex-wrap:wrap;gap:.6rem;margin:.7rem 0}:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
"""


def render(service, token, message=""):
    s, e = service.s, escape
    hidden = f'<input type="hidden" name="token" value="{token}">'
    locked = " disabled" if s.report_only else ""
    out = ["<!doctype html><html lang=en><meta charset=utf-8>"
           '<meta name=viewport content="width=device-width,initial-scale=1">'
           f"<title>Artwork sync</title><style>{STYLE}</style><main><h1>Artwork sync</h1>"
           f'<p class=soft>Folder names last checked: {e(service.last_sync or "not yet")}</p>']
    if message:
        out.append(f'<p class=notice role=status>{e(message)}</p>')
    if s.report_only:
        out.append("<p class=notice><b>Report-only mode.</b> Nothing is being changed. "
                   "Set <code>REPORT_ONLY=false</code> to turn it on.</p>")
    for problem in service.problems.values():
        out.append(f'<p class="notice warn">{e(problem)}</p>')

    rows = service.store.all(
        "select * from renames where status='pending' order by certain desc, kind desc, source")
    out.append(f"<h2>Folder renames ({len(rows)})</h2>")
    if rows:
        out.append(f'<form method=post action=/renames>{hidden}<ul>')
        for r in rows:
            checked = " checked" if r["certain"] else ""
            style = "soft" if r["certain"] else "soft warn"
            note = r["reason"] if r["certain"] else r["reason"] + ". Check before ticking."
            out.append(
                f'<li><label class=row><input type=checkbox name=id value={r["id"]}{checked}>'
                f'<span>{e(r["source"])}<br>&rarr; <b>{e(r["target"])}</b><br>'
                f'<span class="{style}">{"TV" if r["kind"] == "tv" else "Movie"}: {e(note)}</span>'
                '</span></label></li>')
        out.append(f'</ul><div class=actions><button class=main name=action value=approve{locked}>'
                   'Rename ticked folders</button><button name=action value=dismiss>'
                   'Hide ticked</button></div></form>')
    else:
        out.append("<p class=soft>No folders need renaming.</p>")
    hidden_count = service.store.one("select count(*) n from renames where status='dismissed'")["n"]
    out.append(f'<form method=post action=/sync class=actions>{hidden}<button name=action value=check>'
               'Check names now</button>')
    if hidden_count:
        out.append(f"<button name=action value=restore>Show {hidden_count} hidden</button>")
    out.append("</form>")

    reviews = service.store.all("select * from reviews order by title, year")
    out.append(f"<h2>Artwork to review ({len(reviews)})</h2>")
    if reviews:
        out.append("<ul>")
        for r in reviews:
            files = service.store.all("select role from review_files where review=? order by role", r["id"])
            title = f'{r["title"]} ({r["year"]})' if r["year"] else f'{r["title"]} collection'
            out.append(
                f'<li><b>{e(title)}</b><p class="soft warn">{"TV" if r["kind"] == "tv" else "Movies"}: '
                f'{e(r["reason"])}</p><p class=soft>{len(files)} image(s): '
                f'{e(service._summary([f["role"] for f in files]))}</p>'
                f'<form method=post action=/reviews class=actions>{hidden}<input type=hidden name=id value={r["id"]}>'
                f'<input type=text name=folder aria-label="Folder name for {e(title, quote=True)}" '
                f'placeholder="Folder name" value="{e(r["suggestion"], quote=True)}">'
                f'<button class=main name=action value=file{locked}>Put in this folder</button>'
                '<button name=action value=dismiss formnovalidate>Discard</button></form></li>')
        out.append("</ul><p class=soft>Artwork for a title you add to Sonarr or Radarr later is "
                   "filed automatically.</p>")
    else:
        out.append("<p class=soft>Nothing is waiting.</p>")

    out.append("<h2>Recent activity</h2><ul>")
    for r in service.store.all("select * from log order by id desc limit 100"):
        style = ' class=warn' if r["level"] == "warning" else ""
        out.append(f'<li><span class=soft>{e(r["at"])}</span><br><span{style}>{e(r["message"])}</span></li>')
    out.append("</ul></main></html>")
    return "".join(out).encode()


def make_server(service, port, host=""):
    token = secrets.token_urlsafe(24)  # stops other websites submitting the forms

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            logging.getLogger("web").debug(fmt, *args)

        def _send(self, status, body, kind="text/html; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/health":
                return self._send(200, b"ok", "text/plain")
            if url.path != "/":
                return self._send(404, b"Not found", "text/plain")
            message = parse_qs(url.query).get("message", [""])[0][:500]
            self._send(200, render(service, token, message))

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1_000_000:
                return self._send(413, b"Too large", "text/plain")
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            first = lambda name: form.get(name, [""])[0]
            if not hmac.compare_digest(first("token").encode(), token.encode()):
                return self._send(403, b"This page is out of date. Go back and reload it.", "text/plain")
            try:
                message = self._act(urlsplit(self.path).path, first, form)
            except (Refused, ValueError) as error:
                message = str(error)
            except Exception as error:
                logging.exception("Request failed")
                message = f"Something went wrong: {error}"
            self.send_response(303)
            self.send_header("Location", "/?" + urlencode({"message": message}))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _act(self, path, first, form):
            action = first("action")
            if path == "/renames":
                ids = [int(i) for i in form.get("id", [])]
                if not ids:
                    return "Tick at least one folder first."
                if action == "approve":
                    count, messages = service.approve(ids)
                    return " ".join([f"Renamed {count} folder(s)."] + messages[:3])
                if action == "dismiss":
                    service.dismiss(ids)
                    return f"Hid {len(ids)} rename(s)."
            if path == "/reviews":
                if action == "file":
                    service.file_review(int(first("id")), first("folder"))
                    return "Artwork filed."
                if action == "dismiss":
                    service.dismiss_review(int(first("id")))
                    return "Artwork discarded."
            if path == "/sync":
                if action == "restore":
                    service.restore_dismissed()
                service.sync()
                return "Folder names checked."
            raise ValueError("Unknown action")

    return ThreadingHTTPServer((host, port), Handler)
