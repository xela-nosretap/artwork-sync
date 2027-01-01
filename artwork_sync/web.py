"""A small page for approvals. It has no login, so keep it on your own network."""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import re
import secrets
import sys
from datetime import datetime, timedelta
from html import escape
from itertools import groupby
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from PIL import Image

from .jobs import Jobs
from . import maintenance
from .names import IMAGE_FORMATS
from .notify import send_test
from .service import Refused

TABS = {"tv": "Sonarr", "movies": "Radarr"}
PAGES = {**TABS, "health": "Health", "restore": "Restore", "retry": "Failed imports", "activity": "Recent activity", "settings": "Settings"}
ACTIVITY_SHOWN = 1000
THUMBS_SHOWN = 12
BACKUPS_SHOWN = 10

STYLE = """
:root{--bg:#f6f6f4;--card:#fff;--text:#22252a;--soft:#666c75;--line:#dcdeda;--accent:#17695b;--warn:#9a5700}
@media(prefers-color-scheme:dark){:root{--bg:#17191c;--card:#202327;--text:#e7e8e9;--soft:#a0a6ad;--line:#363a40;--accent:#66c5b2;--warn:#e8ad5c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,sans-serif}
main{max-width:60rem;margin:auto;padding:1.5rem 1rem 4rem}h1{font-size:1.5rem;margin:0}.top{display:flex;flex-wrap:wrap;align-items:baseline;gap:0 .6rem}h2{font-size:1.15rem;margin:2.2rem 0 .6rem}
p{margin:.3rem 0}.soft{color:var(--soft);font-size:.9rem}.warn{color:var(--warn)}
.notice{border:1px solid var(--line);background:var(--card);padding:.7rem 1rem;border-radius:8px;margin:1rem 0}
ul{list-style:none;margin:0;padding:0;border:1px solid var(--line);border-radius:8px;background:var(--card)}
li{padding:.7rem 1rem;border-top:1px solid var(--line);overflow-wrap:anywhere}li:first-child{border:0}
label.row{display:flex;gap:.8rem;cursor:pointer}input[type=checkbox]{width:1.2rem;height:1.2rem;flex:none;margin-top:.2rem;accent-color:var(--accent)}
input[type=text]{flex:1 1 16rem;min-width:0;font:inherit;padding:.45rem .6rem;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:inherit}
button{font:inherit;padding:.45rem .9rem;border-radius:6px;border:1px solid var(--accent);background:transparent;color:var(--accent);cursor:pointer}
button.main{background:var(--accent);color:var(--card)}button:disabled{opacity:.45;cursor:default}
.actions{display:flex;flex-wrap:wrap;gap:.6rem;margin:.7rem 0}:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
dl{display:grid;grid-template-columns:minmax(8rem,2fr) 3fr;gap:.4rem 1rem;margin:0}dt{color:var(--soft)}dd{margin:0;overflow-wrap:anywhere}
.tabs{display:flex;flex-wrap:wrap;gap:.3rem;border-bottom:1px solid var(--line);margin-bottom:.8rem}
.tabs a{padding:.55rem 1rem;color:var(--soft);text-decoration:none;border-bottom:3px solid transparent;margin-bottom:-1px}
.tabs a[aria-current]{color:var(--text);font-weight:600;border-color:var(--accent)}
.count{display:inline-block;min-width:1.7rem;padding:0 .45rem;margin-left:.3rem;border-radius:1rem;background:var(--line);color:var(--text);font-size:.85rem;text-align:center}
.thumbs{display:flex;flex-wrap:wrap;gap:.6rem;margin:.6rem 0}.thumbs a{display:block;text-align:center;color:var(--soft);font-size:.8rem}
.thumbs img{display:block;height:9rem;width:auto;min-width:3rem;max-width:100%;object-fit:contain;border-radius:6px;background:#7c8188}
h3.kind{font-size:1rem;margin:1.4rem 0 .4rem}.title{border:1px solid var(--line);border-radius:8px;background:var(--card);padding:.2rem 1rem}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(10rem,1fr));gap:1rem;border:0;margin:.5rem 0 1rem}.cards li{border:0;padding:0}
.cards img{display:block;width:100%;height:9rem;object-fit:contain;border-radius:6px;background:var(--bg)}.cards button{margin-top:.3rem}
details{margin:.6rem 0}summary{cursor:pointer;padding:.4rem 0;font-weight:600}summary .soft{font-weight:400}
.health-section>summary{position:sticky;top:0;z-index:2;background:var(--bg);padding:.65rem 0}
.health-section[open]>summary{border-bottom:1px solid var(--line)}
.health-group{font-size:1rem;margin:.8rem 0 .4rem}
.finding{display:flex;align-items:center;gap:.6rem;flex-wrap:wrap}.finding>span:first-child{flex:1 1 16rem;min-width:0}
.sources{display:flex;gap:.4rem;margin-left:auto;flex-wrap:wrap;justify-content:flex-end}
.sources a,.sources button{font-size:.85rem;padding:.35rem .65rem;border:1px solid var(--accent);border-radius:6px;color:var(--accent);text-decoration:none}
.sources a:hover{background:var(--accent);color:var(--card)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.renames{margin-top:.6rem}.pair,.head{display:grid;grid-template-columns:1.2rem 1fr 1fr;gap:.1rem 1rem}.pair{cursor:pointer}
.head{font-weight:600;font-size:.9rem;color:var(--soft)}.note{grid-column:2/-1}.tag{display:none;color:var(--soft);font-size:.8rem}
@media(max-width:40rem){.head{display:none}.pair{grid-template-columns:1.2rem 1fr;gap:.4rem .8rem}.pair>span{grid-column:2}.tag{display:block}.renames li:nth-child(2){border:0}}
"""


# Follows background work without reloading over ticks or typing.
SCRIPT = """
const sections=document.querySelectorAll('.health-section');
for(const section of sections){
  section.addEventListener('toggle',()=>{
    if(!section.open)return;
    for(const other of sections)if(other!==section)other.open=false;
    // Closing a long section above can move the newly opened heading off screen.
    if(section.dataset.returnY){
      scrollTo(0,Number(section.dataset.returnY));
      delete section.dataset.returnY;
    }else if(section.getBoundingClientRect().top<0)section.scrollIntoView({block:'start'});
  });
}
// Return to the same list after a decision, even on long reports.
const key='health-return';
if(sections.length){
  const saved=sessionStorage.getItem(key);
  sessionStorage.removeItem(key);
  if(saved){
    const [name,y]=JSON.parse(saved);
    for(const section of sections){
      if(section.querySelector('summary').textContent.startsWith(name+' (')){
        section.dataset.returnY=y;
        section.open=true;
      }
    }
  }
  document.addEventListener('submit',event=>{
    if(event.target.getAttribute('action')!='/health-ignore')return;
    const title=event.target.closest('details').querySelector('summary').textContent;
    sessionStorage.setItem(key,JSON.stringify([title.slice(0,title.lastIndexOf(' (')),scrollY]));
  });
}
// Keep the same titles open after restoring something.
const titles=document.querySelectorAll('.title');
if(titles.length){
  const open=new Set(JSON.parse(sessionStorage.getItem('restore-open')||'[]'));
  for(const d of document.querySelectorAll('details[data-key]')){
    d.open=open.has(d.dataset.key);
    d.addEventListener('toggle',()=>{
      d.open?open.add(d.dataset.key):open.delete(d.dataset.key);
      sessionStorage.setItem('restore-open',JSON.stringify([...open]));
    });
  }
  const y=sessionStorage.getItem('restore-y');
  sessionStorage.removeItem('restore-y');
  if(y)scrollTo(0,Number(y));
  document.addEventListener('submit',()=>sessionStorage.setItem('restore-y',scrollY));
}
for(const form of document.querySelectorAll('form[data-confirm]'))
  form.addEventListener('submit',event=>{if(!confirm(form.dataset.confirm))event.preventDefault()});
const box=document.getElementById('working');let touched=false;
addEventListener('input',()=>touched=true);
async function look(){
  try{
    const r=await fetch('/status',{cache:'no-store'});
    if(r.ok){
      const s=await r.json();
      if(s.busy){box.textContent=s.text}
      else if(!touched){location.reload();return}
      else{
        const a=document.createElement('a');a.href=location.href;a.textContent='Reload to see the result';
        box.replaceChildren('Finished. ',a);return
      }
    }
  }catch(e){}
  setTimeout(look,1500)
}
if(box.dataset.busy)setTimeout(look,1000);
"""


def status(service, jobs):
    """Return a line describing current work, or an empty string."""
    unfinished = jobs.unfinished()
    text = service.activity or (unfinished[0].label if unfinished else service.health_progress)
    if not text:
        return ""
    waiting = sum(j.state == "waiting" for j in unfinished)
    return f"{text}\u2026" + (f" ({waiting} more waiting)" if waiting else "")


def review_image(service, review, role, full=False):
    """Return a held image as WebP, or None. Only files the app recorded are read."""
    row = service.store.one("select path from review_files where review=? and role=?", review, role)
    if not row:
        return None
    return image_bytes(service.review_dir / row["path"], full)


def image_bytes(path, full):
    try:
        if full:
            return path.read_bytes()
        with Image.open(path, formats=IMAGE_FORMATS) as image:
            image.thumbnail((640, 360))
            out = io.BytesIO()
            image.save(out, "WEBP", quality=80)
            return out.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def thumbnails(service, review, title, files):
    out = ["<div class=thumbs>"]
    for f in files[:THUMBS_SHOWN]:
        try:
            version = (service.review_dir / f["path"]).stat().st_mtime_ns
        except OSError:
            continue
        # The version lets browsers keep thumbnails without showing a replaced image.
        link = escape("/image?" + urlencode({"review": review, "role": f["role"], "v": version}))
        out.append(f'<a href="{link}&amp;full=1" target=_blank rel=noopener>'
                   f'<img src="{link}" loading=lazy alt="{escape(title)}, {escape(f["role"])}">'
                   f'{escape(f["role"].replace("_", " "))}</a>')
    return "".join(out) + "</div>"


def activity(service):
    """The log, newest first, with a section for each day."""
    e = escape
    rows = service.store.all("select * from log order by id desc limit ?", ACTIVITY_SHOWN)
    out = ["<h2>Recent activity</h2>"]
    if not rows:
        out.append("<p class=soft>Nothing yet.</p>")
    today = service.s.now().date()
    names = {str(today): "Today, ", str(today - timedelta(days=1)): "Yesterday, "}
    for n, (day, entries) in enumerate(groupby(rows, key=lambda r: r["at"][:10])):
        entries = list(entries)
        date = datetime.strptime(day, "%Y-%m-%d")
        warnings = sum(r["level"] == "warning" for r in entries)
        note = f"{len(entries)} {'entry' if len(entries) == 1 else 'entries'}"
        if warnings:
            note += f", {warnings} {'warning' if warnings == 1 else 'warnings'}"
        out.append(f'<details{"" if n else " open"}><summary>{names.get(day, "")}{date:%A} {date.day} {date:%B %Y} '
                   f'<span class=soft>({note})</span></summary><ul>')
        for r in entries:
            style = " class=warn" if r["level"] == "warning" else ""
            out.append(f'<li><span class=soft>{e(r["at"][11:])}</span><br><span{style}>{e(r["message"])}</span></li>')
        out.append("</ul></details>")
    if len(rows) == ACTIVITY_SHOWN:
        out.append(f"<p class=soft>Showing the latest {ACTIVITY_SHOWN:,} entries.</p>")
    return "".join(out)


def address(url):
    """The server part of an address, without any login or key."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}" if parts.netloc else "Not set"


def settings_page(s, hidden):
    e = escape

    def section(title, rows):
        return (f"<h2>{title}</h2><dl>"
                + "".join(f"<dt>{name}</dt><dd>{e(str(value))}</dd>" for name, value in rows) + "</dl>")
    on = bool(s.apprise_url)
    out = [section("Notifications", [
        ("Daily reminder", f"On, at {s.notify_time:%H:%M}" if on else "Off"),
        ("Apprise", address(s.apprise_url)),
        ("Apprise tag", s.apprise_tag or "Not set"),
        ("Link in messages", s.page_url or "Not set")])]
    out.append(f"<form method=post action=/settings class=actions>{hidden}"
               f'<button class=main name=action value=test{"" if on else " disabled"}>'
               "Send test notification</button></form>")
    if not on:
        out.append("<p class=soft>Set <code>APPRISE_URL</code> to turn notifications on.</p>")
    out.append(section("General", [
        ("Mode", "Report only, nothing is changed" if s.report_only else "Live"),
        ("Sonarr", address(s.sonarr_url)), ("Radarr", address(s.radarr_url)),
        ("Daily name check", f"{s.sync_time:%H:%M}"),
        ("No changes between", f"{s.quiet_start:%H:%M} and {s.quiet_end:%H:%M}"),
        ("Old copies kept for", f"{s.keep_days} days"), ("Time zone", s.timezone)]))
    out.append("<p class=soft>To change these, edit <code>.env</code> and redeploy the container.</p>")
    return "".join(out)


def render(service, token, jobs, message="", tab="tv", nonce=""):
    s, e = service.s, escape
    hidden = f'<input type="hidden" name="token" value="{token}">'
    locked = " disabled" if s.report_only else ""
    out = ["<!doctype html><html lang=en><meta charset=utf-8>"
           '<meta name=viewport content="width=device-width,initial-scale=1">'
           f"<title>Artwork sync</title><style>{STYLE}</style><main><div class=top><h1>Artwork sync</h1>"
           f'<span class=soft>{"Build " + e(s.build) if s.build else "Development build"}</span></div>'
           f'<p class=soft>Folder names last checked: {e(service.last_sync or "not yet")}</p>']
    working, busy_items = status(service, jobs), jobs.locked_items()
    out.append(f'<p id=working class=notice role=status{" data-busy=1" if working else " hidden"}>{e(working)}</p>')
    if message:
        out.append(f'<p class=notice role=status>{e(message)}</p>')
    if s.report_only:
        out.append("<p class=notice><b>Report-only mode.</b> Nothing is being changed. "
                   "Set <code>REPORT_ONLY=false</code> to turn it on.</p>")
    for problem in service.problems.values():
        out.append(f'<p class="notice warn">{e(problem)}</p>')

    counts = {kind: service.store.one(
        "select count(*) n from renames where status='pending' and kind=?", kind)["n"] for kind in TABS}
    report = maintenance.health_report(service.store)
    counts["health"] = report.get("count", 0)
    rows = []
    for action in ("restore", "retry"):
        if action == tab:
            rows = sorted(maintenance.inventory(service, tab), key=lambda r: r[-1], reverse=True)
            counts[action] = len(rows)
        else:
            counts[action] = sum(1 for _ in maintenance.inventory_files(service, action))
    out.append("<nav class=tabs aria-label=Sections>")
    for kind, name in TABS.items():
        current = " aria-current=page" if kind == tab else ""
        out.append(f'<a href="/?tab={kind}"{current}>{name} <span class=count>{counts[kind]}'
                   '<span class=sr> to rename</span></span></a>')
    for page in ("health", "restore", "retry", "activity", "settings"):
        current = " aria-current=page" if tab == page else ""
        badge = f' <span class=count>{counts[page]:,}</span>' if page in counts else ""
        out.append(f'<a href="/?tab={page}"{current}>{PAGES[page]}{badge}</a>')
    out.append("</nav>")
    hidden += f'<input type="hidden" name="tab" value="{tab}">'
    end = f"</main><script nonce={nonce}>{SCRIPT}</script></html>"
    if tab in ("health", "restore", "retry"):
        return "".join(out + [maintenance_page(service, tab, hidden, locked, busy_items, report, rows), end]).encode()
    if tab == "activity":
        return "".join(out + [activity(service), end]).encode()
    if tab == "settings":
        return "".join(out + [settings_page(s, hidden), end]).encode()

    app = TABS[tab]
    out.append("<h2>Folder renames</h2>")
    rows = service.store.all(
        "select * from renames where status='pending' and kind=? order by certain desc, source", tab)
    if rows:
        out.append(f"<p class=soft>Only the Kometa folder is renamed. Nothing changes in {app}.</p>"
                   f"<form method=post action=/renames autocomplete=off>{hidden}<ul class=renames>"
                   f"<li class=head aria-hidden=true><span></span><span>Kometa folder now</span>"
                   f"<span>{app} folder (new name)</span></li>")
        for r in rows:
            queued = ("rename", r["id"]) in busy_items
            checked = " disabled" if queued else " checked" if r["certain"] else ""
            style = "soft" if r["certain"] else "soft warn"
            note = r["reason"] if r["certain"] else r["reason"] + ". Check before ticking."
            if queued:
                style, note = "soft", "Waiting to be renamed"
            out.append(
                f'<li><label class=pair><input type=checkbox name=id value={r["id"]}{checked}>'
                f'<span><span class=tag>Kometa folder now</span>{e(r["source"])}</span>'
                f'<span><span class=tag>{app} folder (new name)</span><b>{e(r["target"])}</b></span>'
                f'<span class="note {style}">{e(note[:1].upper() + note[1:])}</span></label></li>')
        out.append(f'</ul><div class=actions><button class=main name=action value=approve{locked}>'
                   'Rename ticked Kometa folders</button><button name=action value=dismiss>'
                   'Hide ticked</button></div></form>')
    else:
        out.append(f"<p class=soft>No Kometa folders need renaming to match {app}.</p>")
    hidden_count = service.store.one(
        "select count(*) n from renames where status='dismissed' and kind=?", tab)["n"]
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
            off = " disabled" if ("review", r["id"]) in busy_items else ""
            files = service.store.all(
                "select role, path from review_files where review=? order by role<>'poster', role", r["id"])
            title = service._label_row(r)
            out.append(
                f'<li><b>{e(title)}</b><p class="soft warn">{"TV" if r["kind"] == "tv" else "Movies"}: '
                f'{e(r["reason"])}</p><p class=soft>{len(files)} image(s): '
                f'{e(service._summary([f["role"] for f in files]))}</p>'
                f'{thumbnails(service, r["id"], title, files)}'
                f'<form method=post action=/reviews class=actions autocomplete=off>{hidden}<input type=hidden name=id value={r["id"]}><input type=hidden name=revision value={r["revision"]}>'
                f'<input type=text name=folder aria-label="Folder name for {e(title, quote=True)}" '
                f'placeholder="Folder name" value="{e(r["suggestion"], quote=True)}">'
                f'<button class=main name=action value=file{off or locked}>Put in this folder</button>'
                f'<button name=action value=dismiss formnovalidate{off or locked}>Discard</button></form></li>')
        out.append("</ul><p class=soft>Artwork for a title you add to Sonarr or Radarr later is "
                   "filed automatically.</p>")
    else:
        out.append("<p class=soft>Nothing is waiting.</p>")

    out.append(end)
    return "".join(out).encode()


def make_server(service, port, host="", jobs=None):
    jobs = jobs or Jobs(service)
    token = secrets.token_urlsafe(24)  # stops other websites submitting the forms

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            logging.getLogger("web").debug(fmt, *args)

        def _send(self, status, body, kind="text/html; charset=utf-8", nonce="",
                  cache="no-store"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                             "connect-src 'self'; img-src 'self'" + (f"; script-src 'nonce-{nonce}'" if nonce else ""))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/health":
                return self._send(200, b"ok", "text/plain")
            if url.path == "/status":
                text = status(service, jobs)
                return self._send(200, json.dumps({"busy": bool(text), "text": text}).encode(),
                                  "application/json")
            query = parse_qs(url.query)
            if url.path == "/backup":
                key = query.get("key", [""])[0]
                path = service.previews.get(key)
                if path and not any(p.is_symlink() for p in (path, path.parent, path.parent.parent)):
                    image = image_bytes(path, "full" in query)
                    if image:
                        return self._send(200, image, "image/webp")
            if url.path == "/image":
                review = query.get("review", [""])[0]
                image = review_image(service, int(review), query.get("role", [""])[0], "full" in query) \
                    if review.isascii() and review.isdigit() and len(review) < 10 else None
                if image:
                    return self._send(200, image, "image/webp", cache="private, max-age=86400")
            if url.path != "/":
                return self._send(404, b"Not found", "text/plain")
            tab = query.get("tab", [""])[0]
            message = query.get("message", [""])[0][:500]
            job = query.get("job", [""])[0]
            job = jobs.get(int(job)) if job.isascii() and job.isdigit() else None
            if job:
                message = job.message
            nonce = secrets.token_urlsafe(16)
            self._send(200, render(service, token, jobs, message, tab if tab in PAGES else "tv", nonce),
                       nonce=nonce)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1_000_000:
                return self._send(413, b"Too large", "text/plain")
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            first = lambda name: form.get(name, [""])[0]
            if not hmac.compare_digest(first("token").encode(), token.encode()):
                return self._send(403, b"This page is out of date. Go back and reload it.", "text/plain")
            answer = {"tab": first("tab") if first("tab") in PAGES else "tv"}
            try:
                result = self._act(urlsplit(self.path).path, first, form)
            except (Refused, ValueError) as error:
                result = str(error)
            except Exception as error:
                logging.exception("Request failed")
                result = f"Something went wrong: {error}"
            answer.update({"message": result} if isinstance(result, str) else {"job": result.id})
            self.send_response(303)
            self.send_header("Location", "/?" + urlencode(answer))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _act(self, path, first, form):
            """Do quick things now and queue the rest; returns a message or a job."""
            action = first("action")
            if path == "/renames":
                ids = [int(i) for i in form.get("id", [])]
                if not ids:
                    return "Tick at least one folder first."
                ids = [i for i in ids if ("rename", i) not in jobs.locked_items()]
                if not ids:
                    return "Those folders are already waiting to be renamed."
                if action == "approve":
                    service.check_can_write()

                    return jobs.submit("rename", ids)
                if action == "dismiss":
                    service.dismiss(ids)
                    return f"Hid {len(ids)} rename(s)."
            if path == "/reviews":
                review, folder = int(first("id")), first("folder")
                item = ("review", review)
                if item in jobs.locked_items():
                    return "That artwork is already being dealt with."
                if action in ("file", "dismiss"):
                    service.check_can_write()
                    revision = int(first("revision"))
                    args = [review, folder, revision] if action == "file" else [review, revision]
                    return jobs.submit(action, args)
            if path == "/health-ignore":
                return maintenance.change_ignore(service.store, first("label"), first("path"), action)
            if path == "/health-scan":
                return maintenance.schedule(service, manual=True)
            if path in ("/restore", "/retry"):
                service.check_can_write()
                key = first("key")
                if not re.fullmatch("[0-9a-f]{64}", key):
                    return "File changed or expired. Reload the page."
                return jobs.submit(path[1:], [key])
            if path == "/restore-all":
                service.check_can_write()
                kind, _, folder = first("title").partition("/")
                entries = [e for e in maintenance.inventory(service, "restore") if e[2:4] == (kind, folder)]
                keys = [e[0] for e in maintenance.restorable(service, entries)]
                if not keys or title_version(keys) != first("version"):
                    return "Files changed or expired. Reload the page."
                return jobs.submit("restore-all", keys)
            if path == "/sync":
                if action == "restore":
                    service.restore_dismissed(first("tab"))

                return jobs.submit("sync", [])
            if path == "/settings" and action == "test":
                if not service.s.apprise_url:
                    return "Set APPRISE_URL first."
                return jobs.add("Sending a test notification", lambda: send_test(service.s))
            raise ValueError("Unknown action")

    class Server(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            # The browser or health check stopped waiting; nothing is wrong here.
            if isinstance(sys.exc_info()[1], ConnectionError):
                logging.getLogger("web").debug("%s hung up", client_address[0])
            else:
                super().handle_error(request, client_address)

    return Server((host, port), Handler)


def health_row(kind, path, label, hidden, ignored):
    full = f"{kind}/{path}" if path else kind
    action, caption = ("unignore", "Un-ignore") if ignored else ("ignore", "Ignore")
    form = (f'<form method=post action=/health-ignore>{hidden}'
            f'<input type=hidden name=label value="{escape(label)}">'
            f'<input type=hidden name=path value="{escape(full)}">'
            f'<button name=action value={action}>{caption}</button></form>')
    # Only the folder identifies the title. Ignore tags in filenames.
    tag = re.search(r"\{tmdb-([0-9]+)\}", path.partition("/")[0], re.I)
    media = "shows" if kind == "tv" else "movies"
    links = []
    for label, base in (("ThePosterDB", "https://theposterdb.com/posters"),
                        ("Mediux", f"https://mediux.io/{media}")):
        if tag:
            links.append(f'<a href="{base}/{tag[1]}" target="_blank" rel="noopener noreferrer">{label}</a>')
        else:
            links.append(f'<button disabled title="No TMDB ID in folder name">{label}</button>')
    if not path:
        path = f"{TABS[kind]} unavailable"
        links.clear()
    return f'<li class=finding><span>{escape(path)}</span><span class=sources>{"".join(links)}{form}</span></li>'


def health_groups(label, paths, hidden, ignored=False):
    out = []
    for kind, title in (("tv", "TV shows"), ("movies", "Movies")):
        entries = [p.partition("/")[2] for p in paths if p.partition("/")[0] == kind]
        if entries:
            out.append(f'<h3 class=health-group>{title} ({len(entries)})</h3><ul>')
            out.extend(health_row(kind, path, label, hidden, ignored) for path in entries)
            out.append("</ul>")
    return "".join(out)


def maintenance_page(service, tab, hidden, locked, busy, report, rows):
    out = [f"<h2>{PAGES[tab]}</h2>"]
    if tab == "health":
        out.append(f'<form method=post action=/health-scan>{hidden}<button class=main>Check artwork now</button></form>'
                   '<p class=soft>Weekly read-only check of TV and movie assets. Collection names and actual episode availability are not verified. Greyed-out buttons mean the folder has no TMDB ID.</p>')
        if not report:
            return "".join(out + ["<p>No completed check yet.</p>"])
        out.append(f'<p>{report["at"]} · {report["folders"]:,} folders · {report["images"]:,} images · {report["count"]:,} findings</p>')
        for label, paths in sorted(report["issues"].items()):
            out.append(f"<details class=health-section name=health-issues><summary>{escape(label)} ({len(paths)})</summary>")
            out.append(health_groups(label, paths, hidden))
            out.append("</details>")
        ignored = report["ignored"]
        total = sum(map(len, ignored.values()))
        out.append(f"<details class=health-section name=health-issues><summary>Ignored ({total})</summary>")
        if not total:
            out.append("<p>No ignored findings in this scan.</p>")
        for label, paths in sorted(ignored.items()):
            out.append(f"<h3>{escape(label)} ({len(paths)})</h3>")
            out.append(health_groups(label, paths, hidden, ignored=True))
        out.append("</details>")
    elif tab == "restore":
        out.append(restore_groups(service, hidden, locked, busy, rows))
    else:
        out.append("<p>Failed originals never expire. Retry sends the whole file back to incoming. "
                   "Previously successful images in a zip can replace current artwork again.</p>")
        reasons = {r["path"]: r for r in service.store.all("select * from failures")}
        out.append(f"<p>{len(rows)} file(s)</p><ul>")
        for key, path, kind, *_ in rows:
            disabled = " disabled" if (tab, key) in busy else locked
            row = reasons.get(str(path))
            detail = f"{row['at']} · {row['reason']}" if row else "See Recent activity for details"
            out.append(f'<li><b>{escape(f"{kind}/{path.name}")}</b><p class=soft>{escape(detail)}</p>'
                       f'<form method=post action=/retry>{hidden}<input type=hidden name=key value="{key}">'
                       f'<button{disabled}>Retry import</button></form></li>')
        out.append("</ul>")
    return "".join(out)


def title_version(keys):
    """Shows whether a title's backups are still those the page listed."""
    return hashlib.sha256("".join(sorted(keys)).encode()).hexdigest()


def restore_groups(service, hidden, locked, busy, rows):
    """Backups by TV shows and movies, then by title. Rows arrive newest first."""
    service.previews = {row[0]: row[1] for row in rows}
    out = [f"<p>Restore replaces the current image and backs it up for {service.s.keep_days} days. "
           "The original folder must still exist. Restore all puts back the most recent saved version of each image, leaving out any you have already restored.</p>"]
    if not rows:
        out.append("<p class=soft>No replaced artwork is saved.</p>")
    when = lambda stamp: f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]} {stamp[9:11]}:{stamp[11:13]}"

    def cards(folder, entries):
        for key, _, _, _, match, _ in entries:
            disabled = " disabled" if ("restore", key) in busy else locked
            name, date = match[1].replace("_", " "), when(match[2])
            about = escape(f"{folder}, {name}, replaced {date}")
            yield (f'<li><a href="/backup?key={key}&amp;full=1" target=_blank rel=noopener>'
                   f'<img loading=lazy alt="{about}" src="/backup?key={key}"></a>'
                   f'<b>{escape(name)}</b><br><span class=soft>{date}</span>'
                   f'<form method=post action=/restore>{hidden}<input type=hidden name=key value="{key}">'
                   f'<button aria-label="Restore {about}"{disabled}>Restore</button></form></li>')

    for kind, heading in (("tv", "TV shows"), ("movies", "Movies")):
        folders = {}
        for row in rows:
            if row[2] == kind:
                folders.setdefault(row[3], []).append(row)
        if not folders:
            continue
        out.append(f"<h3 class=kind>{heading} ({sum(map(len, folders.values()))})</h3>")
        for folder, entries in folders.items():
            latest = when(entries[0][4][2])
            # Main artwork first, then seasons and episodes in order, newest version first.
            entries.sort(key=lambda row: (bool(re.match(r"S(eason)?\d", row[4][1])), row[4][1]))
            group = escape(f"{kind}/{folder}")
            count = f"{len(entries)} image{'' if len(entries) == 1 else 's'}"
            out.append(f'<details class=title data-key="{group}"><summary>{escape(folder)} '
                       f'<span class=soft>({count}, latest {latest})</span></summary>')
            keys = [row[0] for row in maintenance.restorable(service, entries)]
            if len(keys) > 1:
                disabled = " disabled" if any(("restore", key) in busy for key in keys) else locked
                ask = escape(f"Restore the previous version of {len(keys)} images for {folder}?")
                out.append(f'<form method=post action=/restore-all data-confirm="{ask}">{hidden}'
                           f'<input type=hidden name=title value="{group}">'
                           f'<input type=hidden name=version value="{title_version(keys)}">'
                           f'<button{disabled}>Restore all {len(keys)}</button></form>')
            out.append("<ul class=cards>")
            out.extend(cards(folder, entries[:BACKUPS_SHOWN]))
            out.append("</ul>")
            more = entries[BACKUPS_SHOWN:]
            if more:
                out.append(f'<details data-key="{group}/more"><summary>Show {len(more)} more</summary><ul class=cards>')
                out.extend(cards(folder, more))
                out.append("</ul></details>")
            out.append("</details>")
    return "".join(out)
