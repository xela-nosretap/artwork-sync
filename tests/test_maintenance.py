import json
import time
from unittest.mock import patch

from artwork_sync import maintenance as m
from artwork_sync.jobs import Jobs
from artwork_sync.notify import Reminder
from artwork_sync.service import Refused
from artwork_sync.web import render
from tests.test_artwork import Base, picture


class Maintenance(Base):
    def setUp(self):
        super().setUp()
        self.jobs = Jobs(self.service)
        self.addCleanup(self.jobs.stop, 2)

    def page(self, tab):
        return render(self.service, "token", self.jobs, tab=tab).decode()

    def test_health(self):
        self.asset("tv/Missing (2020)/S1E1.webp", b"broken")
        self.asset("tv/Missing (2020)/background.png", picture())
        self.asset("tv/Missing (2020)/background.jpg", picture(fmt="JPEG"))
        self.asset("movies/A & B/poster.gif")
        (self.s.assets / "tv/Empty").mkdir()
        before = self.tree()
        result = m.scan(self.service)
        self.assertEqual(self.tree(), before)
        self.assertEqual(result["images"], 3)
        self.assertEqual(set(result["issues"]), {
            "Unexpected image names", "Unreadable images", "Unexpected dimensions",
            "Duplicate roles", "Missing main posters", "Unsupported format",
            "No certain library match", "Empty folders"})
        page = self.page("health")
        self.assertIn("A &amp; B", page)
        self.assertEqual(page.count("<details class=health-section name=health-issues>"),
                         len(result["issues"]) + 1)
        self.assertIn(".health-section>summary{position:sticky;top:0", page)
        self.assertEqual(json.loads(self.service.store.state("health")), result)
        self.assertIsNone(Reminder(self.service).message())

    def test_schedule(self):
        with patch.object(m, "scan", wraps=m.scan) as scan:
            m.schedule(self.service)
            for _ in range(100):
                if not self.service.health_progress:
                    break
                time.sleep(.01)
            m.schedule(self.service)
            self.assertEqual(scan.call_count, 1)

    def test_restore(self):
        old = picture(fmt="WEBP")
        new = picture(fmt="WEBP", colour="blue")
        self.asset("movies/IT (2017)/poster.webp", old)
        self.service._save("movies", "IT (2017)", "poster", new)
        key = next(m.inventory(self.service, "restore"))[0]
        self.assertIn("/backup?key=" + key, self.page("restore"))
        self.s.report_only = True
        with self.assertRaises(Refused):
            m.recover(self.service, "restore", key)
        self.s.report_only = False
        m.recover(self.service, "restore", key)
        self.assertEqual((self.s.assets / "movies/IT (2017)/poster.webp").read_bytes(), old)
        self.assertIn(new, [p.read_bytes() for p in self.service.replaced_dir.rglob("*.webp")])
        with self.assertRaises(Refused):
            m.recover(self.service, "restore", key)

    def test_restore_groups(self):
        self.assertIn("No replaced artwork", self.page("restore"))
        for folder, roles in (("tv/A & B (2000)", [f"S01E{n:02}" for n in range(1, 13)] + ["poster"]),
                              ("tv/Small (2001)", ["Season01"]), ("movies/IT (2017)", ["poster"])):
            for role in roles:
                path = self.service.replaced_dir / folder / f"{role}.20270101-123456.webp"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(picture(fmt="WEBP"))
        page = self.page("restore")
        shows, movies = page.split("<h3 class=kind>TV shows (14)</h3>")[1].split("<h3 class=kind>Movies (1)</h3>")
        self.assertIn("IT (2017)", movies)
        self.assertNotIn("IT (2017)", shows)
        big = shows.split('data-key="tv/A &amp; B (2000)">')[1].split("class=title")[0]
        first, rest = big.split("Show 3 more")
        self.assertIn("(13 images, latest 2027-01-01 12:34)", first)
        self.assertEqual((first.count("<img"), rest.count("<img")), (10, 3))
        self.assertLess(first.index("<b>poster</b>"), first.index("<b>S01E01</b>"))
        self.assertIn("<b>S01E12</b>", rest)
        self.assertIn("(1 image, latest", shows)
        self.assertNotIn("more</summary>", movies)
        self.assertEqual(page.count("<details"), page.count("</details>"))
        self.assertEqual(page.count("name=key value="), 15)

    def test_restore_all(self):
        import re
        import threading
        from urllib.parse import urlencode
        from urllib.request import urlopen
        from artwork_sync.web import make_server

        folder = self.s.assets / "tv/A & B (2000)"
        roles = ["poster", "S01E01", "S01E02"]
        old, new = picture(fmt="WEBP"), picture(fmt="WEBP", colour="blue")
        for role in roles:
            self.asset(f"tv/A & B (2000)/{role}.webp", picture(fmt="WEBP", colour="green"))
            self.service._save("tv", folder.name, role, old)
            time.sleep(.01)
            self.service._save("tv", folder.name, role, new)
        self.asset("movies/IT (2017)/poster.webp", old)
        self.service._save("movies", "IT (2017)", "poster", new)
        live = lambda: [(folder / f"{r}.webp").read_bytes() for r in roles]
        rows = lambda: [e for e in m.inventory(self.service, "restore") if e[2] == "tv"]

        # One put back by hand stays put back.
        first = next(e for e in m.restorable(self.service, rows()) if e[4][1] == "S01E01")
        m.recover(self.service, "restore", first[0])
        self.assertEqual(live(), [new, old, new])

        server = make_server(self.service, 0, "127.0.0.1", self.jobs)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        page = self.page("restore")
        self.assertEqual(page.count("action=/restore-all"), 1)
        self.assertIn("Restore all 2<", page)
        with urlopen(base + "/?tab=restore") as response:
            token = re.search('name="token" value="([^"]+)"', response.read().decode())[1]
        version = re.search('name=version value="([^"]+)"', page)[1]
        form = dict(token=token, tab="restore", title="tv/A & B (2000)")
        post = lambda v: urlopen(base + "/restore-all", urlencode(dict(form, version=v)).encode()).read()
        self.assertIn(b"Files changed or expired", post("0" * 64))
        self.assertEqual(live(), [new, old, new])
        post(version)
        for _ in range(200):
            if not self.jobs.unfinished():
                break
            time.sleep(.01)
        self.assertEqual(live(), [old, old, old])
        self.assertEqual((self.s.assets / "movies/IT (2017)/poster.webp").read_bytes(), new)
        self.assertNotIn("action=/restore-all", self.page("restore"))

        # New artwork afterwards can be undone again.
        for role in roles:
            self.service._save("tv", folder.name, role, new)
        self.assertEqual(len(m.restorable(self.service, rows())), 3)

    def test_restore_all_carries_on(self):
        for role in ("poster", "S01E01", "S01E02"):
            self.asset(f"tv/Show/{role}.webp", picture(fmt="WEBP"))
            self.service._save("tv", "Show", role, picture(fmt="WEBP", colour="blue"))
        next(self.service.replaced_dir.glob("tv/Show/S01E01.*")).write_bytes(b"bad")
        keys = [e[0] for e in m.restorable(self.service, m.inventory(self.service, "restore"))]
        message = m.recover_all(self.service, keys + ["gone"])
        self.assertIn("Restored 2 image(s) for Show. 1 could not be restored.", message)
        self.assertIn("Skipped 1", message)
        self.s.is_quiet = lambda: True
        with self.assertRaises(Refused):
            m.recover_all(self.service, keys)

    def test_legacy_and_expiry(self):
        path = self.service.replaced_dir / "tv/Show/poster.20250101-123456.webp"
        path.parent.mkdir(parents=True)
        path.write_bytes(picture(fmt="WEBP"))
        key = next(m.inventory(self.service, "restore"))[0]
        with self.assertRaises(Refused):
            m.recover(self.service, "restore", key)
        path.unlink()
        with self.assertRaises(Refused):
            m.recover(self.service, "restore", key)

    def test_retry(self):
        path = self.s.incoming / "tv/A & B.png"
        path.write_bytes(b"bad")
        self.poll()
        self.assertIn("A &amp; B.png", self.page("retry"))
        self.assertIn("1 image(s) failed", self.page("retry"))
        key = next(m.inventory(self.service, "retry"))[0]
        path.write_bytes(b"other")
        self.s.is_quiet = lambda: True
        with self.assertRaises(Refused):
            m.recover(self.service, "retry", key)
        self.s.is_quiet = lambda: False
        job = self.jobs.submit("retry", [key])
        for _ in range(100):
            if job.state == "done":
                break
            time.sleep(.01)
        self.assertIn("Returned", job.message)
        self.assertEqual({p.read_bytes() for p in self.s.incoming.rglob("*.png")}, {b"other", b"bad"})
        self.assertFalse(list(m.inventory(self.service, "retry")))

    def test_http_restore(self):
        import re
        import threading
        from urllib.parse import urlencode
        from urllib.request import urlopen
        from artwork_sync.web import make_server

        old = picture(fmt="WEBP")
        self.asset("movies/IT (2017)/poster.webp", old)
        self.service._save("movies", "IT (2017)", "poster", picture(fmt="WEBP", colour="red"))
        server = make_server(self.service, 0, "127.0.0.1", self.jobs)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        with urlopen(base + "/?tab=restore") as response:
            page = response.read().decode()
        token = re.search('name="token" value="([^"]+)"', page)[1]
        key = re.search('name=key value="([^"]+)"', page)[1]
        with urlopen(base + "/backup?key=" + key + "&full=1") as response:
            self.assertEqual(response.read(), old)
        with urlopen(base + "/restore", urlencode(dict(token=token, tab="restore", key=key)).encode()) as response:
            self.assertIn("tab=restore", response.url)
        for _ in range(100):
            if not self.jobs.unfinished():
                break
            time.sleep(.01)
        self.assertEqual((self.s.assets / "movies/IT (2017)/poster.webp").read_bytes(), old)

    def test_health_links_by_folder(self):
        self.asset("tv/Never Mind the Buzzcocks (2021) {tmdb-133855}/bad.png")
        self.asset("movies/A & B (2010) {tmdb-123}/bad.png")
        self.asset("movies/No ID/bad {tmdb-999}.png")
        m.scan(self.service)
        page = self.page("health").split("Unreadable images (3)")[1].split("</details>")[0]
        tv, movies = page.split("Movies (2)")
        self.assertEqual(page.count('target="_blank" rel="noopener noreferrer"'), 4)
        self.assertIn("TV shows (1)", tv)
        self.assertIn("https://theposterdb.com/posters/133855", tv)
        self.assertIn("https://mediux.io/shows/133855", tv)
        self.assertIn("A &amp; B", movies)
        self.assertIn("https://theposterdb.com/posters/123", movies)
        self.assertIn("https://mediux.io/movies/123", movies)
        self.assertNotIn("/999", movies)
        self.assertEqual(movies.count("<button disabled"), 2)

    def test_maintenance_counts_on_all_tabs(self):
        page = self.page("tv")
        for name in ("Health", "Restore", "Failed imports"):
            self.assertIn(f"{name} <span class=count>0<", page)
        self.asset("movies/IT (2017)/poster.webp", picture(fmt="WEBP"))
        for colour in ("red", "blue"):
            self.service._save("movies", "IT (2017)", "poster", picture(fmt="WEBP", colour=colour))
        (self.s.incoming / "tv/bad.png").write_bytes(b"bad")
        self.poll()
        self.asset("tv/Example/bad.png", b"broken")
        report = m.scan(self.service)
        for tab in ("tv", "movies", "health", "restore", "retry", "settings", "activity"):
            page = self.page(tab)
            self.assertIn(f'Health <span class=count>{report["count"]}<', page)
            self.assertIn("Restore <span class=count>2<", page)
            self.assertIn("Failed imports <span class=count>1<", page)
        next(self.service.failed_dir.rglob("*.png")).unlink()
        self.assertIn("Failed imports <span class=count>0<", self.page("tv"))

    def test_ignore_health_http(self):
        import re
        import threading
        from urllib.parse import urlencode
        from urllib.request import urlopen
        from artwork_sync.web import make_server

        path = 'tv/A & B/bad.png'
        self.asset(path, b"bad")
        count = m.scan(self.service)["count"]
        label = "Unreadable images"
        server = make_server(self.service, 0, "127.0.0.1", self.jobs)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        with urlopen(base + "/?tab=health") as response:
            token = re.search('name="token" value="([^"]+)"', response.read().decode())[1]

        def post(action):
            data = urlencode(dict(tab="health", token=token, action=action, label=label, path=path))
            with urlopen(base + "/health-ignore", data.encode()) as response:
                return response.read().decode()

        self.assertIn("Ignored (1)", post("ignore"))
        m.scan(self.service)
        page = post("ignore")
        self.assertIn(f"Health <span class=count>{count-1}<", self.page("movies"))
        active, ignored = page.split("Ignored (1)")
        self.assertIn("Unexpected image names", active)
        self.assertNotIn(label, active)
        self.assertIn(label, ignored)
        self.assertIn("Un-ignore", ignored)
        self.assertIn("Ignored (0)", post("unignore"))
        self.assertIn(f"Health <span class=count>{count}<", self.page("movies"))
