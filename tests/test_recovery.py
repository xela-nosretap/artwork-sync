import os
import sqlite3
import time
from unittest.mock import patch

from artwork_sync.jobs import Jobs
from artwork_sync.notify import Reminder
from artwork_sync.service import Service, Refused
from artwork_sync.store import SCHEMA, Store
from tests.test_artwork import Base, picture


class Recovery(Base):
    def setUp(self):
        super().setUp()
        self.app = self.service
        self.db = self.app.store
        self.path = self.s.incoming / "movies/Unknown (2020).png"

    def test_migration_and_no_reuse(self):
        path = self.s.data / "legacy.db"
        with sqlite3.connect(path) as db:
            db.executescript(SCHEMA.replace(" autoincrement", ""))
            db.execute("insert into reviews(id,title) values(10,'Original')")
            db.execute("insert into renames(id,source) values(4,'Old')")
        store = Store(path)
        for table, previous in (("reviews", 10), ("renames", 4)):
            self.assertEqual(store.one(f"select id from {table}")[0], previous)
            store.run(f"delete from {table}")
            self.assertGreater(store.run(f"insert into {table} default values"), previous)

    def test_backup_collision(self):
        for value in (b"original", b"one", b"two"):
            self.app._save("movies", "Film", "poster", value)
        self.assertEqual({p.read_bytes() for p in self.app.replaced_dir.rglob("*.webp")},
                         {b"original", b"one"})

    def test_report_only(self):
        self.path.write_bytes(picture())
        self.poll()
        self.s.report_only = True
        old = next(self.app.processed_dir.iterdir())
        os.utime(old, (1, 1))
        self.app.clean_up()
        self.assertTrue(old.exists())
        with self.assertRaises(Refused):
            self.app.dismiss_review(1)

    def test_alternatives_and_stale_action(self):
        self.path.write_bytes(picture())
        self.poll()
        old = self.db.one("select * from reviews")
        self.path.write_bytes(picture(colour="red"))
        self.poll()
        with self.assertRaises(Refused):
            self.app.dismiss_review(old["id"], old["revision"])
        self.assertEqual(len(self.db.all("select * from reviews")), 2)
        self.assertEqual(len({p.read_bytes() for p in self.app.review_dir.rglob("*.webp")}), 2)
        self.app.retry_reviews()
        self.assertEqual(len(self.db.all("select * from reviews")), 2)

    def test_partial_zip(self):
        self.add_zip("movies", "set.zip", {"IT (2017).png": picture(), "bad.png": b"bad"})
        self.poll()
        self.assertEqual(len(self.tree()), 1)
        self.assertFalse(list(self.app.processed_dir.iterdir()))
        self.assertIn("set.zip", Reminder(self.app).message()[1])

    def test_retries_survive_restart(self):
        bad = self.path.with_suffix(".zip")
        bad.write_bytes(b"broken")
        self.poll()
        self.service = Service(self.s, lambda k, s: self.libs[k])
        self.poll()
        for attempt in range(1, 4):
            self.assertEqual(self.db.one("select attempts from intake")[0], attempt)
            self.db.run("update intake set retry=0")
            self.poll()
        self.assertFalse(bad.exists())
        self.assertEqual(next(self.app.failed_dir.rglob("*.zip")).read_bytes(), b"broken")

    def test_pause_and_cache(self):
        self.add_zip("tv", "set.zip", {f"Shameless (2004) - S01E{i}.png": picture() for i in range(5)})
        save = self.app._save
        def pause(*args):
            save(*args)
            self.s.is_quiet = lambda: True
        with patch.object(self.app, "_save", pause):
            self.poll()
        self.assertEqual(len(self.tree()), 1)
        self.s.is_quiet = lambda: False
        with patch.object(self.app, "folders", wraps=self.app.folders) as scans:
            with patch.object(self.app, "_save", wraps=save) as saves:
                self.poll()
                self.assertEqual(saves.call_count, 4)
            self.assertEqual(scans.call_count, 1)
        self.assertEqual(len(self.tree()), 5)

    def test_queue_restart(self):
        self.path.write_bytes(picture())
        self.poll()
        row = self.db.one("select * from reviews")
        self.s.is_quiet = lambda: True
        jobs = Jobs(self.app)
        jobs.submit("file", [row["id"], "Chosen", row["revision"]])
        jobs.stop(2)
        self.assertTrue(self.db.one("select * from queue"))
        self.s.is_quiet = lambda: False
        jobs = Jobs(self.app)
        self.addCleanup(jobs.stop, 2)
        for _ in range(100):
            if not jobs.unfinished():
                break
            time.sleep(.02)
        self.assertEqual(self.tree(), ["movies/Chosen/poster.webp"])
        self.assertFalse(self.db.one("select * from queue"))

    def test_reconcile(self):
        self.path.write_bytes(picture())
        self.poll()
        next(self.app.review_dir.rglob("*.webp")).unlink()
        extra = self.app.review_dir / "orphan.webp"
        extra.write_bytes(b"keep")
        with self.assertLogs("artwork", level="WARNING") as logs:
            self.app.reconcile()
        self.assertEqual(len(logs.output), 2)
        self.assertTrue(extra.exists())
        self.assertTrue(self.app._incomplete)
