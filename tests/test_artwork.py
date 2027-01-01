import io
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, time as clock
from html import unescape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from PIL import Image

from artwork_sync import library, names
from artwork_sync.config import Settings
from artwork_sync.jobs import Jobs
from artwork_sync.library import Item, Library
from artwork_sync.notify import Reminder, Unsure, send, send_test
from artwork_sync.service import Refused, Service
from artwork_sync.web import make_server, render


def picture(mode="RGB", fmt="PNG", colour=0):
    out = io.BytesIO()
    Image.new(mode, (20, 30), colour).save(out, fmt)
    return out.getvalue()


TV = [
    Item("tvdb:1", "I Am a Killer", 2018, "I Am a Killer (2018)"),
    Item("tvdb:2", "Shameless (US)", 2011, "Shameless US (2011)"),
    Item("tvdb:3", "Shameless", 2004, "Shameless (2004)"),
    Item("tvdb:4", "Batman: The Animated Series", 1992, "Batman The Animated Series (1992)"),
    Item("tvdb:5", "Fool Me Once", 2024, "Fool Me Once (2024)"),
    Item("tvdb:6", "Shōgun", 2024, "Shogun (2024)"),
    Item("tvdb:7", "Star Trek: The Animated Series", 1973,
         "Star Trek The Animated Series (1973)", 1992, ("Star Trek",)),
]
MOVIES = [
    Item("tmdb:1", "Avengers: Endgame", 2019, "Avengers- Endgame (2019)", 1),
    Item("tmdb:2", "The Avengers", 2012, "The Avengers (2012)", 2),
    Item("tmdb:3", "It", 2017, "IT (2017)", 3),
]


class Names(unittest.TestCase):
    def test_artwork(self):
        cases = {
            "High Potential (2024)": ("High Potential", 2024, "poster"),
            "High Potential (2024) - Season 01": ("High Potential", 2024, "Season01"),
            "High Potential (2024) - Season 1 - Backdrop": ("High Potential", 2024, "Season01_background"),
            "High Potential (2024) - Backdrop": ("High Potential", 2024, "background"),
            "High Potential (2024) - Specials": ("High Potential", 2024, "Season00"),
            "High Potential (2024) - S1 E2": ("High Potential", 2024, "S01E02"),
            "One Piece (1999) - S01 E100": ("One Piece", 1999, "S01E100"),
            "America in Color (2017) - Logo": ("America in Color", 2017, "logo"),
            "I Play Rocky (2026) - Square Art": ("I Play Rocky", 2026, "square_art"),
            "Avengers - Endgame (2019)": ("Avengers - Endgame", 2019, "poster"),
            "The Avengers Collection": ("The Avengers", None, "poster"),
            "The Avengers Collection - Backdrop": ("The Avengers", None, "background"),
            "Avengers - Endgame (2019) - Something": ("Avengers - Endgame", 2019, None),
        }
        for stem, expected in cases.items():
            art = names.parse_artwork(stem)
            self.assertEqual((art.title, art.year, art.role), expected, stem)
        self.assertTrue(names.parse_artwork("The Avengers (2012) - Thumb").ignored)

    def test_folder(self):
        f = names.parse_folder("Star Wars (1977) {imdb-tt0076759} {tmdb-11}")
        self.assertEqual((f.title, f.year, f.tmdb), ("Star Wars", 1977, 11))
        self.assertIsNone(names.parse_folder("Avengers").year)
        for bad in ("", ".", "..", "../x", "a/b", "a\\b", ".hidden", "a\nb"):
            with self.assertRaises(ValueError):
                names.safe_folder(bad)


class Matching(unittest.TestCase):
    def test_match(self):
        lib = Library(TV)
        for title, year, folder in [
            ("I AM A KILLER", 2018, "I Am a Killer (2018)"),
            ("Shameless", 2011, "Shameless US (2011)"),
            ("Shameless", 2004, "Shameless (2004)"),
            ("Batman - The Animated Series", 1992, "Batman The Animated Series (1992)"),
            ("Shogun", 2024, "Shogun (2024)"),
            ("Star Trek", 1973, "Star Trek The Animated Series (1973)"),
        ]:
            self.assertEqual(lib.match(title, year).item.folder, folder)
        near = lib.match("Fool Me Once", 2023)
        self.assertIsNone(near.item)
        self.assertEqual(near.suggestions[0].year, 2024)
        self.assertIsNone(lib.match("Nope", 2000).item)
        self.assertEqual(lib.match("Anything", 1900, 1992).item.id, "tvdb:7")

    def test_two_titles_is_not_a_match(self):
        lib = Library([Item("a", "Foo!", 2000, "Foo! (2000)"), Item("b", "Foo", 2000, "Foo (2000)")])
        self.assertIsNone(lib.match("Foo", 2000).item)


class Base(unittest.TestCase):
    report_only = False

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.s = Settings(root / "in", root / "assets", root / "data",
                          report_only=self.report_only, settle_seconds=0)
        self.s.is_quiet = lambda at=None: False
        for d in (self.s.incoming, self.s.assets):
            for kind in ("tv", "movies"):
                (d / kind).mkdir(parents=True)
        self.libs = {"tv": Library(TV), "movies": Library(MOVIES)}
        self.service = Service(self.s, lambda kind, s: self.libs[kind])

    def asset(self, path, data=b"old"):
        p = self.s.assets / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def add_zip(self, kind, name, files):
        with zipfile.ZipFile(self.s.incoming / kind / name, "w") as z:
            for n, data in files.items():
                z.writestr(n, data)

    def poll(self):
        self.service.process_incoming()
        self.service.process_incoming()

    def tree(self):
        return sorted(str(p.relative_to(self.s.assets)) for p in self.s.assets.rglob("*") if p.is_file())

    def pending(self):
        return {(r["source"], r["target"], r["certain"]) for r in
                self.service.store.all("select * from renames where status='pending'")}


class Intake(Base):
    def test_zip(self):
        self.asset("movies/Avengers/poster.webp")
        self.add_zip("movies", "The Avengers Collection Set [x].zip", {
            "Avengers - Endgame (2019).png": picture(),
            "Avengers - Endgame (2019) - Logo.png": picture("RGBA", colour=(1, 2, 3, 0)),
            "Avengers - Endgame (2019) - Thumb.jpg": picture(fmt="JPEG"),
            "The Avengers Collection.png": picture(),
            "../../evil (2000).png": picture(),
            "info.txt": b"hi",
        })
        self.poll()
        self.assertEqual(self.tree(), [
            "movies/Avengers- Endgame (2019)/logo.webp",
            "movies/Avengers- Endgame (2019)/poster.webp",
            "movies/Avengers/poster.webp"])
        logo = Image.open(self.s.assets / "movies/Avengers- Endgame (2019)/logo.webp")
        self.assertEqual((logo.format, logo.convert("RGBA").getpixel((0, 0))[3]), ("WEBP", 0))
        self.assertEqual([p for p in self.s.incoming.rglob("*") if p.is_file()], [])
        self.assertEqual(len(list(self.service.processed_dir.iterdir())), 1)
        # The replaced collection poster was kept.
        kept = [p for p in self.service.replaced_dir.rglob("*") if p.is_file()]
        self.assertEqual([p.read_bytes() for p in kept], [b"old"])
        self.assertEqual([r["title"] for r in self.service.store.all("select * from reviews")], ["evil"])

    def test_waits_until_copy_finishes(self):
        self.s.settle_seconds = 60
        p = self.s.incoming / "tv" / "Shameless (2004).png"
        p.write_bytes(picture()[:20])
        self.poll()
        p.write_bytes(picture())
        self.poll()
        self.assertEqual(self.tree(), [])
        self.s.settle_seconds = 0
        self.poll()
        self.assertEqual(self.tree(), ["tv/Shameless (2004)/poster.webp"])

    def test_startup_scan(self):
        self.s.settle_seconds = 60
        (self.s.incoming / "tv" / "Shameless (2004).png").write_bytes(picture())
        self.service.process_incoming(startup=True)
        self.assertEqual(self.tree(), [])  # may still be copying
        restarted = Service(self.s, lambda kind, s: self.libs[kind])
        with mock.patch("artwork_sync.service.time.time", return_value=time.time() + 61):
            restarted.process_incoming(startup=True)
        self.assertEqual(self.tree(), ["tv/Shameless (2004)/poster.webp"])

    def test_bad_files_are_kept(self):
        (self.s.incoming / "tv/broken.zip").write_bytes(b"not a zip")
        (self.s.incoming / "tv/set.rar").write_bytes(b"rar")
        (self.s.incoming / "tv/._Shameless (2004).png").write_bytes(b"mac")
        self.poll(); self.poll()
        self.assertTrue((self.s.incoming / "tv/broken.zip").exists())
        self.assertTrue((self.s.incoming / "tv/set.rar").exists())
        logged = self.service.store.all("select * from log")
        self.assertEqual(len(logged), 2)

    def test_api_down_leaves_files(self):
        (self.s.incoming / "tv/Shameless (2004).png").write_bytes(picture())
        good = self.libs.pop("tv")
        self.poll()
        self.assertEqual(self.tree(), [])
        self.libs["tv"] = good
        self.poll()
        self.assertEqual(len(self.tree()), 1)

    def test_quiet_time(self):
        self.s.is_quiet = lambda at=None: True
        (self.s.incoming / "tv/Shameless (2004).png").write_bytes(picture())
        self.poll()
        self.assertEqual(self.tree(), [])
        with self.assertRaises(Refused):
            self.service.approve([1])

    def test_review(self):
        (self.s.incoming / "movies/Violent Night (2022).png").write_bytes(picture())
        (self.s.incoming / "movies/Violent Night Collection.png").write_bytes(picture())
        self.poll()
        self.assertEqual(self.tree(), [])
        rows = {r["year"]: r["id"] for r in self.service.store.all("select * from reviews")}
        with self.assertRaises(Refused):
            self.service.file_review(rows[0], "../x")
        self.service.file_review(rows[0], "Violent Night")
        self.libs["movies"] = Library(MOVIES + [Item("tmdb:9", "Violent Night", 2022, "Violent Night (2022)", 9)])
        self.service.sync()
        self.assertEqual(self.tree(), ["movies/Violent Night (2022)/poster.webp", "movies/Violent Night/poster.webp"])
        self.assertEqual(list(self.service.review_dir.iterdir()), [])

    def test_new_art_joins_folder_waiting_for_rename(self):
        self.asset("tv/I AM A KILLER (2018)/poster.webp")
        self.service.sync()
        (self.s.incoming / "tv/I Am a Killer (2018) - Season 1.png").write_bytes(picture())
        self.poll()
        self.assertEqual(self.tree(), ["tv/I AM A KILLER (2018)/Season01.webp", "tv/I AM A KILLER (2018)/poster.webp"])

    def test_clean_up_only_own_copies(self):
        self.asset("tv/Shameless (2004)/poster.webp")
        old = self.service.processed_dir / "old.zip"
        old.write_bytes(b"x")
        for p in (old, self.s.assets / "tv/Shameless (2004)/poster.webp"):
            os.utime(p, (1, 1))
        self.service.clean_up()
        self.assertFalse(old.exists())
        self.assertEqual(len(self.tree()), 1)


class Sync(Base):
    def test_plan_and_approve(self):
        for f in ("I AM A KILLER (2018)", "Shameless (2011)", "Shameless (2004)", "Fool Me Once (2023)", "Demon Slayer", "Unknown (1999)"):
            self.asset(f"tv/{f}/poster.webp", f.encode())
        self.service.sync()
        self.assertEqual(self.pending(), {
            ("I AM A KILLER (2018)", "I Am a Killer (2018)", 1),
            ("Shameless (2011)", "Shameless US (2011)", 1),
            ("Fool Me Once (2023)", "Fool Me Once (2024)", 0)})
        ids = [r["id"] for r in self.service.store.all("select id from renames where certain=1")]
        self.assertEqual(self.service.approve(ids), (2, []))
        self.assertIn("I Am a Killer (2018)", self.service.folders("tv"))
        self.assertEqual((self.s.assets / "tv/Shameless US (2011)/poster.webp").read_bytes(), b"Shameless (2011)")
        self.assertEqual(self.service.approve(ids)[0], 0)
        self.assertEqual(len(self.tree()), 6)

    def test_adding_tmdb_ids(self):
        self.asset("tv/Shogun (2024)/poster.webp")
        self.service.sync()
        # Title, year and format all change at once; only the ID still matches.
        new = "Shogun Renamed (2025) {tmdb-126308}"
        self.libs["tv"] = Library([Item("tvdb:6", "Shogun Renamed", 2025, new, 126308)])
        self.service.sync()
        self.assertEqual(self.pending(), {("Shogun (2024)", new, 1)})
        self.service.approve([r["id"] for r in self.service.store.all("select id from renames")])
        self.service.sync()
        self.assertEqual(self.pending(), set())
        self.assertEqual(self.tree(), [f"tv/{new}/poster.webp"])

    def test_never_merges(self):
        self.asset("tv/Shameless (2011)/poster.webp", b"a")
        self.asset("tv/Shameless US (2011)/poster.webp", b"b")
        self.service.sync()
        self.assertEqual(self.pending(), set())
        with self.assertRaises(Refused):
            self.service._rename("tv", "Shameless (2011)", "Shameless US (2011)")
        # Appears after the list was made
        self.asset("tv/I AM A KILLER (2018)/poster.webp")
        self.service.sync()
        (row,) = self.service.store.all("select id from renames")
        os.rename(self.s.assets / "tv/I AM A KILLER (2018)", self.s.assets / "tv/gone")
        self.assertEqual(self.service.approve([row["id"]])[0], 0)

    def test_two_folders_for_one_title(self):
        self.asset("tv/Batman- The Animated Series (1992)/a.webp")
        self.asset("tv/Batman_ The Animated Series (1992)/a.webp")
        self.service.sync()
        self.assertEqual({c for _, _, c in self.pending()}, {0})

    def test_dismissed_stays_hidden(self):
        self.asset("tv/Fool Me Once (2023)/poster.webp")
        self.service.sync()
        self.service.dismiss([r["id"] for r in self.service.store.all("select id from renames")])
        self.service.sync()
        self.assertEqual(self.pending(), set())
        self.service.restore_dismissed("movies")
        self.assertEqual(self.pending(), set())
        self.service.restore_dismissed("tv")
        self.assertEqual(len(self.pending()), 1)

    def test_api_failure_keeps_list(self):
        self.asset("tv/Fool Me Once (2023)/poster.webp")
        self.service.sync()
        self.libs.pop("tv")
        self.service.sync()
        self.assertEqual(len(self.pending()), 1)
        self.assertIn("tv", self.service.problems)


class ReportOnly(Base):
    report_only = True

    def test_changes_nothing(self):
        self.asset("tv/I AM A KILLER (2018)/poster.webp")
        incoming = self.s.incoming / "tv/Shameless (2004).png"
        incoming.write_bytes(picture())
        before = self.tree()
        self.service.sync()
        self.poll(); self.poll()
        self.assertEqual(self.tree(), before)
        self.assertTrue(incoming.exists())
        with self.assertRaises(Refused):
            self.service.approve([1])
        text = [r["message"] for r in self.service.store.all("select * from log")]
        self.assertEqual(sum("Would file 1" in t for t in text), 1)


class Web(Base):
    def test_page(self):
        self.asset("tv/I AM A KILLER (2018)/poster.webp")
        self.asset("movies/It (2017)/poster.webp")
        (self.s.incoming / "movies/<b>X & Y (2022).png").write_bytes(picture())
        self.service.sync(); self.poll()
        server = make_server(self.service, 0, "127.0.0.1")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        get = lambda p: urllib.request.urlopen(base + p).read().decode()
        page = get("/")
        self.assertIn("I Am a Killer (2018)", page)
        self.assertIn("&lt;b&gt;X &amp; Y", page)
        self.assertNotIn("<b>X &", page)
        self.assertIn("Sonarr <span class=count>1<", page)
        self.assertIn("Radarr <span class=count>1<", page)
        self.assertNotIn("<b>IT (2017)</b>", page)
        movies = get("/?tab=movies")
        self.assertIn("<b>IT (2017)</b>", movies)
        self.assertNotIn("I AM A KILLER (2018)</span>", movies)
        self.assertIn("Kometa folder now", movies)
        self.assertIn("Radarr folder (new name)", movies)
        self.assertIn("Sonarr folder (new name)", get("/?tab=other"))
        row = self.service.store.one("select id from renames where kind='tv'")["id"]

        def post(token):
            body = urllib.parse.urlencode({"token": token, "id": row, "action": "approve"}).encode()
            return urllib.request.urlopen(base + "/renames", body).read().decode()
        with self.assertRaises(urllib.error.HTTPError) as error:
            post("wrong")
        self.assertEqual(error.exception.code, 403)
        error.exception.close()
        self.assertIn("I AM A KILLER (2018)", self.service.folders("tv"))

        # While other work holds the lock, a click must still come straight back.
        token = page.split('name="token" value="')[1].split('"')[0]
        status = lambda: json.loads(get("/status"))
        self.assertFalse(status()["busy"])
        with urllib.request.urlopen(base + "/") as reply:
            nonce = reply.read().decode().split("<script nonce=")[1].split(">")[0]
            self.assertIn(f"script-src 'nonce-{nonce}'", reply.headers["Content-Security-Policy"])

        # A caller that gives up isn't an error.
        with mock.patch("sys.stderr", io.StringIO()) as noise:
            caller = socket.create_connection(("127.0.0.1", server.server_port))
            caller.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            caller.sendall(b"GET /health HT")
            caller.close()
            time.sleep(.2)
            self.assertEqual(noise.getvalue(), "")
        release, held = threading.Event(), threading.Event()

        def hold():
            with self.service._doing("Processing big.zip"):
                held.set(); release.wait(10)
        threading.Thread(target=hold, daemon=True).start()
        held.wait(5)
        self.addCleanup(release.set)
        started = time.monotonic()
        waiting = post(token)
        self.assertLess(time.monotonic() - started, 2)
        self.assertIn("Processing big.zip", waiting)
        self.assertIn("Waiting to be renamed", waiting)
        self.assertIn("already waiting", post(token))
        self.assertTrue(status()["busy"])
        self.assertIn("I AM A KILLER (2018)", self.service.folders("tv"))
        release.set()
        for _ in range(100):
            if not status()["busy"]:
                break
            time.sleep(.05)
        self.assertIn("Renamed 1 folder(s).", get("/?tab=tv&job=1"))
        self.assertIn("I Am a Killer (2018)", self.service.folders("tv"))


    def test_review_images(self):
        (self.s.incoming / "movies/Big & Bold (2022).png").write_bytes(picture())
        self.poll()
        row = self.service.store.one("select * from review_files")
        # Make it large, so shrinking shows.
        Image.new("RGB", (1000, 1500)).save(self.service.review_dir / row["path"])
        page = render(self.service, "t", Jobs()).decode()
        link = unescape(page.split('<img src="')[1].split('"')[0])
        server = make_server(self.service, 0, "127.0.0.1")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        for extra, size in (("", (240, 360)), ("&full=1", (1000, 1500))):
            with urllib.request.urlopen(base + link + extra) as reply:
                self.assertEqual(reply.headers["Content-Type"], "image/webp")
                self.assertEqual(Image.open(io.BytesIO(reply.read())).size, size)
        for bad in ("review=99&role=poster", "review=x&role=poster", "review=1&role=../../artwork.db", ""):
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(f"{base}/image?{bad}")
            self.assertEqual(error.exception.code, 404)
            error.exception.close()
        # A missing file must not break the page.
        (self.service.review_dir / row["path"]).unlink()
        self.assertNotIn("<img", render(self.service, "t", Jobs()).decode())

    def test_activity(self):
        self.s.now = lambda: datetime(2026, 12, 31, 9, 0)
        add = "insert into log (at,level,message) values (?,?,?)"
        self.service.store.run(add, "2026-12-01 10:00:00", "info", "oldest")
        self.service.store.run(add, "2026-12-30 10:00:00", "warning", "<i>older")
        self.service.store.run(add, "2026-12-31 08:00:00", "info", "newest")
        page = render(self.service, "t", Jobs(), tab="activity").decode()
        order = ["Today, Thursday 31 December 2026", "newest", "Yesterday, Wednesday 30 December 2026",
                 "1 entry, 1 warning", "&lt;i&gt;older", "Tuesday 1 December 2026", "oldest"]
        places = [page.index(text) for text in order]
        self.assertEqual(places, sorted(places))
        self.assertEqual(page.count("<details open>"), 1)
        self.assertNotIn("Artwork to review", page)
        self.assertNotIn("newest", render(self.service, "t", Jobs()).decode())


    def test_settings(self):
        page = lambda: render(self.service, "t", Jobs(), tab="settings").decode()
        self.assertIn("Development build", page())
        self.assertIn("value=test disabled", page())
        self.s.build, self.s.sonarr_key, self.s.radarr_key = "42", "sonarrkey", "radarrkey"
        self.s.sonarr_url = "http://me:password@sonarr:8989"
        self.s.apprise_url = "http://apprise:8000/notify/secret"
        for text in ("Build 42<", "http://apprise:8000<", "http://sonarr:8989<", "value=test>"):
            self.assertIn(text, page())
        for text in ("secret", "sonarrkey", "radarrkey", "password"):
            self.assertNotIn(text, page())

        server = make_server(self.service, 0, "127.0.0.1")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        token = urllib.request.urlopen(base + "/?tab=settings").read().decode().split('name="token" value="')[1].split('"')[0]
        body = urllib.parse.urlencode({"token": token, "tab": "settings", "action": "test"}).encode()
        with mock.patch("artwork_sync.web.send_test", return_value="Test sent.") as sent:
            with urllib.request.urlopen(base + "/settings", body) as reply:
                self.assertIn("tab=settings", reply.url)
                url = reply.url
            for _ in range(100):
                text = urllib.request.urlopen(url).read().decode()
                if "Test sent." in text:
                    break
                time.sleep(.02)
        self.assertIn("Test sent.", text)
        sent.assert_called_once_with(self.s)

    def test_test_message(self):
        self.assertIn("delivered", send_test(self.s, mock.Mock()))
        self.assertIn("may still arrive", send_test(self.s, mock.Mock(side_effect=Unsure)))
        self.assertIn("answered 404", send_test(self.s, mock.Mock(side_effect=RuntimeError("Apprise answered 404"))))
        self.assertEqual(self.service.store.state("reminded"), "")


class Reminders(Base):
    def setUp(self):
        super().setUp()
        self.s.apprise_url, self.s.page_url = "http://apprise/notify/secret", "http://page"
        self.at(8)
        self.sent = []

    def at(self, hour, day=1):
        self.s.now = lambda: datetime(2026, 1, day, hour, 0)

    def hold(self, count=1):
        for n in range(count):
            self.service.store.run("insert into reviews (kind,title,title_key,year,reason) values (?,?,?,?,?)",
                                   "movies", f"Film {n:02}", f"film{n}", 2000, "not in the library")

    def reminder(self):
        return Reminder(self.service, lambda *a: self.sent.append(a))

    def test_once_a_day(self):
        self.hold(12)
        self.reminder().check()
        self.assertEqual(self.sent, [])  # too early
        self.at(9)
        self.reminder().check()
        self.reminder().check()  # as after a restart
        self.assertEqual(len(self.sent), 1)
        _, title, body, _ = self.sent[0]
        self.assertIn("12 items need", title)
        self.assertIn("Film 09 (2000): not in the library\n- and 2 more", body)
        self.assertTrue(body.endswith("http://page"))
        self.at(9, day=2)
        self.reminder().check()
        self.assertEqual(len(self.sent), 2)

    def test_nothing_waiting_or_off(self):
        self.at(9)
        self.reminder().check()
        self.at(9, day=2)
        self.hold()
        self.s.apprise_url = ""
        self.reminder().check()
        self.assertEqual(self.sent, [])

    def test_failures(self):
        self.hold(); self.at(9)
        send_mock = mock.Mock(side_effect=[RuntimeError("Apprise answered 424"), RuntimeError("again"), None])
        reminder = Reminder(self.service, send_mock)
        reminder.check(); reminder.check()
        self.assertEqual(send_mock.call_count, 1)  # waits before trying again
        for _ in range(3):
            reminder._retry_at = 0
            reminder.check()
        self.assertEqual(send_mock.call_count, 3)
        warnings = self.service.store.all("select * from log where level='warning'")
        self.assertEqual(len(warnings), 1)
        self.at(9, day=2)
        unsure = Reminder(self.service, mock.Mock(side_effect=Unsure))
        unsure.check(); unsure.check()
        self.assertEqual(unsure._send.call_count, 1)

    def test_send(self):
        seen, answers = [], [200, 204, 424, 504]

        class Apprise(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(answers[len(seen) - 1])
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Apprise)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/notify/secret"
        send(url, "T", "B", "tag")
        self.assertEqual(seen[0], ("/notify/secret", {"title": "T", "body": "B", "type": "info", "tag": "tag"}))
        for _ in range(2):
            with self.assertRaises(RuntimeError) as error:
                send(url, "T", "B")
            self.assertNotIn("secret", str(error.exception))
        self.assertNotIn("tag", seen[1][1])
        with self.assertRaises(Unsure):
            send(url, "T", "B")


class Background(unittest.TestCase):
    def test_failures_and_stop(self):
        jobs = Jobs()

        def refuse():
            raise Refused("Not now")
        with self.assertLogs(level="ERROR"):
            first, second = jobs.add("a", refuse), jobs.add("b", lambda: 1 / 0)
            third = jobs.add("c", lambda: "fine")
            for _ in range(100):
                if not jobs.unfinished():
                    break
                time.sleep(.02)
        self.assertEqual((first.message, third.message), ("Not now", "fine"))
        self.assertIn("Something went wrong", second.message)

        go, began = threading.Event(), threading.Event()
        current = jobs.add("d", lambda: (began.set(), go.wait(5), "finished")[-1])
        dropped = jobs.add("e", lambda: "should not run")
        self.assertIs(jobs.add("e", lambda: "twice"), dropped)
        began.wait(5)
        threading.Timer(.1, go.set).start()
        jobs.stop(5)
        self.assertEqual((current.message, dropped.state), ("finished", "waiting"))


class Config(unittest.TestCase):
    def test_env(self):
        env = {"SONARR_API_KEY": "a", "RADARR_API_KEY": "b"}
        self.assertTrue(Settings.from_env(env).report_only)
        self.assertTrue(Settings.from_env({**env, "REPORT_ONLY": "no"}).report_only)
        self.assertFalse(Settings.from_env({**env, "REPORT_ONLY": "False"}).report_only)
        with self.assertRaises(ValueError):
            Settings.from_env({})
        with self.assertRaises(ValueError):
            Settings.from_env({**env, "APPRISE_URL": "apprise/notify/x"})
        s = Settings.from_env({**env, "NOTIFY_TIME": "", "APPRISE_URL": ""})
        self.assertEqual((s.notify_time, s.apprise_url), (clock(9, 0), ""))
        blank = {n: "" for n in ("KEEP_DAYS", "SYNC_TIME", "QUIET_START", "POLL_SECONDS", "PORT",
                                 "TZ", "SONARR_URL", "DATA_DIR", "REPORT_ONLY")}
        self.assertEqual(Settings.from_env({**env, **blank}), Settings.from_env(env))
        for name, value in (("KEEP_DAYS", "-1"), ("KEEP_DAYS", "0"), ("KEEP_DAYS", "x"), ("SYNC_TIME", "25:00"),
                            ("QUIET_END", "7"), ("WEBP_QUALITY", "101"), ("PORT", "0"), ("TZ", "Nope/Zone")):
            with self.assertRaisesRegex(ValueError, name):
                Settings.from_env({**env, name: value})
        self.assertTrue(s.is_quiet(datetime(2026, 1, 1, 6, 30)))
        self.assertFalse(s.is_quiet(datetime(2026, 1, 1, 7, 30)))
        s.quiet_start, s.quiet_end = clock(23, 0), clock(1, 0)
        self.assertTrue(s.is_quiet(datetime(2026, 1, 1, 0, 30)))


if __name__ == "__main__":
    unittest.main()
