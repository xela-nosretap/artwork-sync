"""Problems found in the January 2027 audit."""
import os
import zipfile

from artwork_sync import maintenance as m
from artwork_sync.library import Item, Library
from artwork_sync.notify import Reminder
from artwork_sync.service import Refused
from tests.test_artwork import TV, Base, picture

OLD = "I Am a Killer (2018)"
NEW = OLD + " {tmdb-81356}"


class Audit(Base):
    def test_damaged_zip_member(self):
        path = self.s.incoming / "tv/set.zip"
        titles = ["I Am a Killer (2018)", "Shameless (2004)", "Fool Me Once (2024)"]
        with zipfile.ZipFile(path, "w") as z:
            for title in titles:
                z.writestr(title + ".png", picture())
        data = bytearray(path.read_bytes())
        data[data.find(b"IDAT", data.find(titles[1].encode())) + 6] ^= 0xFF
        path.write_bytes(data)
        self.poll()
        self.assertEqual(self.tree(), [f"tv/{titles[2]}/poster.webp", f"tv/{titles[0]}/poster.webp"])
        self.assertEqual([p.name for p in self.service.failed_dir.rglob("*.zip")], ["set.zip"])

    def test_disguised_formats(self):
        for fmt in ("GIF", "TIFF", "BMP"):
            path = self.s.incoming / f"tv/Shameless (2004) - Season {len(fmt)}.png"
            path.write_bytes(picture(fmt=fmt))
            self.poll()
        self.assertEqual(self.tree(), [])
        self.assertEqual(len(list(self.service.failed_dir.rglob("*.png"))), 3)

    def prepare(self):
        """A show with one backup and two ignored findings."""
        self.asset(f"tv/{OLD}/Season01.webp", picture(fmt="WEBP"))
        self.asset(f"tv/{OLD}/odd.webp", picture(fmt="WEBP"))
        self.asset(f"tv/{OLD} extra (2018)/Season01.webp", picture(fmt="WEBP"))
        self.service._save("tv", OLD, "Season01", picture(fmt="WEBP", colour="blue"))
        self.service.sync()
        m.scan(self.service)
        m.change_ignore(self.service.store, "Missing main posters", f"tv/{OLD}", "ignore")
        m.change_ignore(self.service.store, "Unexpected image names", f"tv/{OLD}/odd.webp", "ignore")
        m.change_ignore(self.service.store, "Missing main posters", f"tv/{OLD} extra (2018)", "ignore")
        self.libs["tv"] = Library([Item("tvdb:1", "I Am a Killer", 2018, NEW, 81356), *TV[1:]])

    def check_followed(self):
        for rescan in (False, True):
            if rescan:
                m.scan(self.service)
            ignored = m.health_report(self.service.store)["ignored"]
            self.assertEqual(sorted(ignored["Missing main posters"]), [f"tv/{OLD} extra (2018)", f"tv/{NEW}"])
            self.assertEqual(ignored["Unexpected image names"], [f"tv/{NEW}/odd.webp"])
        (entry,) = m.inventory(self.service, "restore")
        m.recover(self.service, "restore", entry[0])
        self.assertEqual((self.s.assets / "tv" / NEW / "Season01.webp").read_bytes(), picture(fmt="WEBP"))

    def test_approved_rename(self):
        self.prepare()
        self.service.sync()
        ids = [r["id"] for r in self.service.store.all("select id from renames")]
        self.assertEqual(self.service.approve(ids), (1, []))
        self.check_followed()

    def test_renamed_elsewhere(self):
        self.prepare()
        os.rename(self.s.assets / "tv" / OLD, self.s.assets / "tv" / NEW)
        self.s.report_only = True
        self.service.sync()
        self.assertTrue((self.service.replaced_dir / "tv" / OLD).exists())
        self.s.report_only = False
        self.service.sync()
        self.check_followed()

    def test_backups_join_and_retry(self):
        self.prepare()
        root = self.service.replaced_dir / "tv"
        (root / NEW).mkdir()
        (root / NEW / "poster.20250101-123456.webp").write_bytes(b"other")
        os.rename(self.s.assets / "tv" / OLD, self.s.assets / "tv" / NEW)
        root.chmod(0o500); (root / NEW).chmod(0o500)
        try:
            self.service.sync()
        finally:
            root.chmod(0o700); (root / NEW).chmod(0o700)
        if os.getuid():
            self.assertEqual(len(list((root / NEW).iterdir())), 1)
        self.service.sync()
        self.assertEqual(len(list((root / NEW).iterdir())), 2)

    def test_finder_files(self):
        for name in ("One (1999)", "Two (1999)", "Three (1999)"):
            (self.s.incoming / f"tv/{name}.png").write_bytes(picture())
            self.poll()
        one, two, three = [r["id"] for r in self.service.store.all("select id from reviews order by id")]
        for review in (one, two):
            (self.service.review_dir / str(review) / ".DS_Store").write_bytes(b"x")
        (self.service.review_dir / str(three) / "mine.txt").write_bytes(b"x")
        self.service.dismiss_review(one)
        self.service.reconcile()
        self.assertEqual(self.service._incomplete, {three})
        self.service.file_review(two, "Two (1999)")
        before = self.tree()
        with self.assertRaises(Refused):
            self.service.file_review(three, "Three (1999)")
        self.assertEqual(self.tree(), before)  # refused before copying anything
        self.assertTrue((self.service.review_dir / str(three) / "mine.txt").exists())

        # The failed folder.
        self.service.store.run("delete from reviews")
        (self.service.failed_dir / "tv/abc").mkdir(parents=True)
        for path in (".DS_Store", "tv/.DS_Store", "tv/abc/.DS_Store"):
            (self.service.failed_dir / path).write_bytes(b"x")
        self.assertIsNone(Reminder(self.service).message())
        self.assertEqual(list(m.inventory(self.service, "retry")), [])
