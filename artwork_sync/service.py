"""Processes new artwork and keeps asset folder names matched to the library."""
from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageOps

from . import library, names
from .store import Store

KINDS = ("tv", "movies")
MAX_IMAGE_BYTES = 100 * 1024 * 1024
MAX_ZIP_BYTES = 4 * 1024 * 1024 * 1024
LIBRARY_MAX_AGE = 600
# One damaged image, including a damaged or locked zip member. The rest can carry on.
BAD_IMAGE = (OSError, ValueError, SyntaxError, EOFError, RuntimeError, zlib.error,
             zipfile.BadZipFile, Image.DecompressionBombError)

logger = logging.getLogger("artwork")


class Refused(Exception):
    """An action that can't be done right now; the message is shown to the user."""


class Service:
    def __init__(self, settings, loader=library.load):
        self.s = settings
        self._loader = loader
        self.lock = threading.RLock()
        settings.data.mkdir(parents=True, exist_ok=True)
        self.review_dir = settings.data / "review"
        self.processed_dir = settings.data / "processed"
        self.replaced_dir = settings.data / "replaced"
        for d in (self.review_dir, self.processed_dir, self.replaced_dir):
            d.mkdir(exist_ok=True)
        self.store = Store(settings.data / "artwork.db")
        self.failed_dir = settings.data / "failed"
        self.failed_dir.mkdir(exist_ok=True)
        self._batch = {}
        self.previews = {}
        self.health_lock = threading.Lock()
        self.health_progress = ""
        previous = json.loads(self.store.state("health") or "{}")
        self.health_due = previous.get("timestamp", 0) + 7 * 86400
        self._libraries = {}
        self._seen = {}
        self._reported = {}
        self.last_sync = ""
        self.problems = {}
        self._incomplete = set()
        self.activity = ""  # what is happening now, for the page

    # -- helpers ----------------------------------------------------------

    def log(self, message, level="info"):
        logger.log(logging.WARNING if level == "warning" else logging.INFO, message)
        self.store.run("insert into log (at,level,message) values (?,?,?)",
                       self.s.now().strftime("%Y-%m-%d %H:%M:%S"), level, message)
        self.store.run("delete from log where id <= (select max(id) from log) - 5000")

    @contextmanager
    def _doing(self, text):
        """Hold the lock for some work and say what it is."""
        with self.lock:
            before, self.activity = self.activity, text
            try:
                yield
            finally:
                self.activity = before

    def library(self, kind, fresh=False):
        cached = self._libraries.get(kind)
        if cached and not fresh and time.monotonic() - cached[0] < LIBRARY_MAX_AGE:
            return cached[1]
        lib = self._loader(kind, self.s)
        self._libraries[kind] = (time.monotonic(), lib)
        return lib

    def folders(self, kind):
        """Map each folder's normalised name to its real name on disk."""
        with os.scandir(self.s.assets / kind) as entries:
            return {names.nfc(e.name): e.name for e in entries
                    if not e.name.startswith((".", "@")) and e.is_dir()}

    def _folders(self, kind):
        return self._batch[kind] if kind in self._batch else self.folders(kind)

    def check_can_write(self):
        if self.s.report_only:
            raise Refused("Report-only mode is on, so nothing can be changed.")
        if self.s.is_quiet():
            raise Refused(f"Kometa may be running. Try again after {self.s.quiet_end:%H:%M}.")

    # -- new artwork ------------------------------------------------------

    def ready_files(self, kind, startup=False):
        """Files that have stopped changing since an earlier look.

        At startup there was no earlier look, so go by when the disk last saw
        a change. Copying keeps a file's modified time but not its ctime.
        """
        root = self.s.incoming / kind
        ready, present = [], set()
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if any(p.startswith(".") for p in relative.parts) or path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            signature = (stat.st_size, stat.st_mtime_ns)
            present.add(path)
            previous = self._seen.get(path)
            if not previous or previous[0] != signature:
                self._seen[path] = (signature, time.monotonic())
                if startup and stat.st_size and time.time() - stat.st_ctime >= self.s.settle_seconds:
                    ready.append((path, signature))
            elif stat.st_size and time.monotonic() - previous[1] >= self.s.settle_seconds:
                ready.append((path, signature))
        for path in [p for p in self._seen if root in p.parents and p not in present]:
            del self._seen[path]
            self._reported.pop(path, None)
            self.store.run("delete from intake where path=?", str(path))
        return ready

    def process_incoming(self, startup=False):
        with self.lock:
            for kind in KINDS:
                # A file already reported on is left until it changes.
                ready = [(p, sig) for p, sig in self.ready_files(kind, startup)
                         if self._reported.get(p) != sig]
                if not ready:
                    continue
                if self.s.is_quiet() and not self.s.report_only:
                    continue
                try:
                    lib = self.library(kind)
                except Exception as error:
                    self._problem(kind, error)
                    continue
                self.problems.pop(kind, None)
                self._batch[kind] = self.folders(kind)
                try:
                    for path, signature in ready:
                        try:
                            with self._doing(f"Processing {path.name}"):
                                self._import(kind, path, signature, lib)
                        except Refused:
                            return  # resume at the next unprocessed member after quiet time
                finally:
                    self._batch.clear()

    def _import(self, kind, path, signature, lib):
        if self.s.report_only or path.suffix.lower() not in names.IMAGE_EXTENSIONS | {".zip"}:
            try:
                self._process_file(kind, path, lib)
            except Exception as error:
                self.log(f"Could not inspect {path.name}: {error}", "warning")
            self._reported[path] = signature
            return
        self.check_can_write()
        key = str(path)
        row = self.store.one("select * from intake where path=? and signature=?", key, str(signature))
        if row and row["retry"] > time.time():
            return
        if not row:
            self.store.run("insert or replace into intake values (?,?,0,0,0,0)", key, str(signature))
        try:
            complete = self._process_file(kind, path, lib, row)
            self.check_can_write()
            stat = path.stat()
            if (stat.st_size, stat.st_mtime_ns) != signature:
                return
            self._archive(path, failed=not complete)
        except Refused:
            raise
        except Exception as error:
            delays = (300, 900, 3600)
            attempt = row["attempts"] if row else 0
            if attempt < len(delays):
                delay = delays[attempt]
                self.store.run("update intake set attempts=attempts+1,retry=? where path=?",
                               time.time() + delay, key)
                self.log(f"Could not process {path.name}: {error}. Retry in {delay//60} minutes", "warning")
                return
            self.check_can_write()
            stat = path.stat()
            if (stat.st_size, stat.st_mtime_ns) != signature:
                return
            self.log(f"Retries exhausted for {path.name}: {error}", "warning")
            self._archive(path, failed=True, reason=str(error))
        self.store.run("delete from intake where path=?", key)
        self._seen.pop(path, None)

    def _problem(self, kind, error):
        app = "Sonarr" if kind == "tv" else "Radarr"
        message = f"Could not read from {app}: {error}"
        if self.problems.get(kind) != message:
            self.log(message, "warning")
        self.problems[kind] = message

    def _images(self, path):
        """Yield (file name, bytes) for a loose image or each image in a zip."""
        if path.suffix.lower() in names.IMAGE_EXTENSIONS:
            if path.stat().st_size > MAX_IMAGE_BYTES:
                raise ValueError("image is too large")
            yield path.name, path.read_bytes
            return
        with zipfile.ZipFile(path) as archive:
            members = [m for m in archive.infolist() if not m.is_dir()]
            if sum(m.file_size for m in members) > MAX_ZIP_BYTES:
                raise ValueError("zip contents are too large")
            for m in members:
                name = m.filename
                if not m.flag_bits & 0x800:  # not marked as UTF-8, but may be
                    try:
                        name = name.encode("cp437").decode("utf-8")
                    except UnicodeError:
                        pass
                base = name.replace("\\", "/").rsplit("/", 1)[-1]
                if base.startswith(".") or Path(base).suffix.lower() not in names.IMAGE_EXTENSIONS:
                    continue

                def read(m=m):
                    if m.file_size > MAX_IMAGE_BYTES:
                        raise ValueError("image is too large")
                    return archive.read(m)
                yield base, read

    def _process_file(self, kind, path, lib, row=None):
        if path.suffix.lower() not in names.IMAGE_EXTENSIONS | {".zip"}:
            self.log(f"Left in incoming, only zips and images are supported: {path.name}", "warning")
            return False
        filed, held, skipped, count = {}, set(), [], 0
        errors = row["errors"] if row else 0
        start = row["position"] if row else 0
        for count, (name, read) in enumerate(self._images(path), 1):
            if count <= start:
                continue
            if not self.s.report_only:
                self.check_can_write()
            art = names.parse_artwork(Path(name).stem)
            if art.ignored:
                skipped.append(name)
                continue
            if not art.role:
                errors += 1
                if not self.s.report_only:
                    self._checkpoint(path, count, errors)
                self.log(f"Don't know what this image is for: {name}", "warning")
                continue
            folder, reason, suggestion = self.destination(kind, art, lib)
            if self.s.report_only:
                if folder:
                    filed.setdefault(folder, []).append(art.role)
                else:
                    held.add(f"{self._label(art)} ({reason})")
                continue
            try:
                webp = self.to_webp(read())
                if folder:
                    self._save(kind, folder, art.role, webp)
                    filed.setdefault(folder, []).append(art.role)
                else:
                    self._hold(kind, art, webp, reason, suggestion)
                    held.add(f"{self._label(art)} ({reason})")
            except BAD_IMAGE as error:
                if isinstance(error, OSError) and error.errno:
                    raise  # disk trouble: keep the original and report it
                errors += 1
                self.log(f"Could not read the image {name}: {error}", "warning")
            self._checkpoint(path, count, errors)
        if not count:
            self.log(f"No images found in {path.name}", "warning")
            return False
        would = "Would file" if self.s.report_only else "Filed"
        for folder, roles in filed.items():
            self.log(f"{would} {len(roles)} image(s) in {kind}/{folder}: {self._summary(roles)}")
        for label in sorted(held):
            self.log(f"{'Would hold' if self.s.report_only else 'Held'} for review: {label}", "warning")
        if skipped:
            self.log(f"Skipped {len(skipped)} thumb image(s) Kometa doesn't use from {path.name}")
        if errors:
            self.log(f"{path.name}: {errors} failed image(s). Original retained in failed", "warning")
        return not errors

    def _checkpoint(self, path, position, errors):
        self.store.run("update intake set position=?, errors=? where path=?", position, errors, str(path))

    @staticmethod
    def _summary(roles):
        episodes = [r for r in roles if re.match(r"S\d+E\d+", r)]
        other = sorted(set(roles) - set(episodes))
        return ", ".join(other + ([f"{len(episodes)} episode(s)"] if episodes else []))

    @staticmethod
    def _label(art):
        return f"{art.title} ({art.year})" if art.year else f"{art.title} collection"

    @staticmethod
    def _label_row(review):
        return f"{review['title']} ({review['year']})" if review["year"] else f"{review['title']} collection"

    def destination(self, kind, art, lib):
        """Return (folder, reason, suggestion); folder is None when unsure."""
        present = self._folders(kind)
        if art.year is None:
            exact = [f for f in present if names.parse_folder(f).year is None
                     and names.key(f) == names.key(art.title)]
            loose = [f for f in present if names.parse_folder(f).year is None
                     and self._collection_key(f) == self._collection_key(art.title)]
            for found in (exact, loose):
                if len(found) == 1:
                    return found[0], "", ""
            return None, "no collection folder with this name", art.title
        match = lib.match(art.title, art.year)
        if match.item:
            return self._current_folder(kind, match.item, present, lib), "", ""
        suggestion = match.suggestions[0].folder if match.suggestions else ""
        return None, match.reason, suggestion

    @staticmethod
    def _collection_key(name):
        name = re.sub(r" Collection$", "", name)
        return names.key(re.sub(r"^The ", "", name, flags=re.I))

    def _current_folder(self, kind, item, present, lib):
        """Use an existing folder awaiting a rename, so artwork stays together."""
        if item.folder in present:
            return item.folder
        row = self.store.one("select folder from links where kind=? and item=?", kind, item.id)
        if row and row["folder"] in present and row["folder"] not in lib.by_folder:
            return row["folder"]
        row = self.store.one(
            "select source from renames where kind=? and item=? and certain=1 and status='pending'",
            kind, item.id)
        if row and row["source"] in present:
            return row["source"]
        return item.folder

    def to_webp(self, data):
        with Image.open(io.BytesIO(data), formats=names.IMAGE_FORMATS) as image:
            image.load()
            if image.format == "WEBP":
                return data
            image = ImageOps.exif_transpose(image)
            alpha = "A" in image.getbands() or "transparency" in image.info
            image = image.convert("RGBA" if alpha else "RGB")
            out = io.BytesIO()
            image.save(out, "WEBP", quality=self.s.quality, method=4)
            return out.getvalue()

    def _save(self, kind, folder, role, data):
        folder = names.safe_folder(folder)
        self.check_can_write()
        real = self._folders(kind).get(folder, folder)
        directory = self.s.assets / kind / real
        directory.mkdir(exist_ok=True)
        if kind in self._batch:
            self._batch[kind][folder] = real
        target = directory / f"{role}.webp"
        if target.exists():
            if target.read_bytes() == data:
                return
            stamp = self.s.now().strftime("%Y%m%d-%H%M%S")
            backup = self.replaced_dir / kind / real / f"{role}.{stamp}.{uuid.uuid4().hex}.webp"
            backup.parent.mkdir(parents=True, exist_ok=True)
            with backup.open("xb") as out, target.open("rb") as src:
                shutil.copyfileobj(src, out)
        temporary = directory / f".{role}.webp.partial"
        try:
            temporary.write_bytes(data)
            self.check_can_write()
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _archive(self, path, failed=False, reason=""):
        if failed:
            directory = self.failed_dir / path.relative_to(self.s.incoming).parts[0] / uuid.uuid4().hex
            directory.mkdir(parents=True)
            target = directory / path.name
            if not reason:
                row = self.store.one("select errors from intake where path=?", str(path))
                reason = (f"{row['errors']} image(s) failed. Check Recent activity."
                          if row and row["errors"] else "No usable images found")
            self.store.run("insert or replace into failures values (?, ?, ?)", str(target),
                           reason, self.s.now().strftime("%Y-%m-%d %H:%M"))
            shutil.move(str(path), str(target))
            return
        stamp = self.s.now().strftime("%Y%m%d-%H%M%S")
        target, n = self.processed_dir / f"{stamp} {path.name}", 1
        while target.exists():
            target, n = self.processed_dir / f"{stamp}-{n} {path.name}", n + 1
        shutil.move(str(path), str(target))
        os.utime(target)  # so the 30 days start now

    def clean_up(self):
        """Remove this app's own old copies. Never touches the assets folder."""
        if self.s.report_only or self.s.is_quiet():
            return
        limit = time.time() - self.s.keep_days * 86400
        for root in (self.processed_dir, self.replaced_dir):
            for path in root.rglob("*"):
                if path.is_file() and not path.is_symlink() and path.stat().st_mtime < limit:
                    if self.s.is_quiet():
                        return
                    path.unlink()

    # -- artwork waiting for a decision -----------------------------------

    def _hold(self, kind, art, data, reason, suggestion):
        self.check_can_write()
        k, year = names.key(art.title) or art.title, art.year or 0
        variants = self.store.all(
            "select r.id, f.path from reviews r join review_files f on r.id=f.review "
            "where kind=? and year=? and (title_key=? or substr(title_key,1,length(?)+1)=?||char(31)) "
            "and role=?", kind, year, k, k, k, art.role)
        for variant in variants:
            if (self.review_dir / variant["path"]).read_bytes() == data:
                return
        if variants:
            reason = "Alternative versions available. Choose manually"
            for variant in variants:
                self.store.run("update reviews set reason=?,revision=revision+1 where id=?", reason, variant["id"])
            k += "\x1f" + uuid.uuid4().hex
        self.store.run(
            "insert into reviews (kind,title,title_key,year,reason,suggestion,created) "
            "values (?,?,?,?,?,?,?) on conflict (kind,title_key,year) do update "
            "set suggestion=excluded.suggestion",
            kind, art.title, k, year, reason, suggestion, self.s.now().strftime("%Y-%m-%d"))
        review = self.store.one(
            "select id from reviews where kind=? and title_key=? and year=?", kind, k, year)["id"]
        directory = self.review_dir / str(review)
        directory.mkdir(exist_ok=True)
        path = directory / f"{art.role}.webp"
        temporary = path.with_suffix(".partial")
        try:
            temporary.write_bytes(data)
            self.check_can_write()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        self.store.run("insert or replace into review_files values (?,?,?)",
                       review, art.role, str(path.relative_to(self.review_dir)))

    def file_review(self, review_id, folder, revision=None):
        with self._doing("Filing artwork"):
            self.check_can_write()
            review = self.store.one("select * from reviews where id=?", review_id)
            if review and revision is not None and review["revision"] != revision:
                raise Refused("Artwork changed. Reload before filing.")
            if not review:
                raise Refused("That artwork has already been dealt with.")
            try:
                folder = names.safe_folder(folder)
            except ValueError as error:
                raise Refused(str(error))
            files = self.store.all("select * from review_files where review=?", review_id)
            self._check_untracked(review_id)
            if review_id in self._incomplete or not files or any(
                    not (self.review_dir / f["path"]).is_file() for f in files):
                raise Refused("Review files need attention. Check Recent activity.")
            for f in files:
                self._save(review["kind"], folder, f["role"],
                           (self.review_dir / f["path"]).read_bytes())
            self._remove_review(review_id)
            self.log(f"Filed {len(files)} held image(s) in {review['kind']}/{folder}")

    def dismiss_review(self, review_id, revision=None):
        with self.lock:
            self.check_can_write()
            review = self.store.one("select * from reviews where id=?", review_id)
            if review and revision is not None and review["revision"] != revision:
                raise Refused("Artwork changed. Reload before discarding.")
            if review:
                self._remove_review(review_id)
                self.log(f"Dismissed held artwork: {review['title']}")

    def _check_untracked(self, review_id):
        directory = self.review_dir / str(int(review_id))
        if directory.exists():
            known = {self.review_dir / r["path"] for r in self.store.all(
                "select path from review_files where review=?", review_id)}
            if any(p not in known and not names.is_litter(p.name) for p in directory.iterdir()):
                raise Refused("Untracked files in review folder. Check before removing.")

    def _remove_review(self, review_id):
        self.check_can_write()
        self._check_untracked(review_id)
        directory = self.review_dir / str(int(review_id))
        if directory.exists():
            shutil.rmtree(directory)
        self.store.run("delete from review_files where review=?", review_id)
        self.store.run("delete from reviews where id=?", review_id)

    def reconcile(self):
        """Keep unmatched files for inspection. Never discard uncertain records."""
        with self.lock:
            self._incomplete.clear()
            recorded = set()
            for row in self.store.all("select id from reviews"):
                rid = row["id"]
                files = self.store.all("select path from review_files where review=?", rid)
                paths = {self.review_dir / f["path"] for f in files}
                recorded.update(paths)
                if not paths or not all(p.is_file() for p in paths):
                    self._incomplete.add(rid)
                    self.log(f"Review {rid} has missing files. Automatic filing paused", "warning")
            for path in self.review_dir.rglob("*"):
                if path.is_file() and path not in recorded and not names.is_litter(path.name):
                    self.log(f"Untracked review file retained: {path}", "warning")
                    if path.parent.name.isdigit():
                        self._incomplete.add(int(path.parent.name))
            for kind in KINDS:
                for path in (self.s.assets / kind).glob(".renaming *"):
                    source = path.name[len(".renaming "):]
                    if not source or source.startswith(".") or not self.store.one(
                            "select id from renames where kind=? and source=? and status='pending'",
                            kind, names.nfc(source)):
                        self.log(f"Unrecognised temporary folder retained: {path}", "warning")
                        continue
                    old = path.with_name(source)
                    if not self.s.report_only and not self.s.is_quiet() and not os.path.lexists(old):
                        os.rename(path, old)
                        self.log(f"Restored interrupted rename: {old.name}")
                    else:
                        self.log(f"Check interrupted rename: {path}", "warning")
            for row in self.store.all("select path from intake"):
                if not Path(row["path"]).exists():
                    self.store.run("delete from intake where path=?", row["path"])

    def retry_reviews(self):
        """File held artwork that now has a certain match."""
        if self.s.report_only or self.s.is_quiet():
            return
        reserved = set()
        for row in self.store.all("select payload from queue"):
            action, args = json.loads(row["payload"])
            if action in ("file", "dismiss"):
                reserved.add(args[0])
        for review in self.store.all("select * from reviews"):
            if review["id"] in reserved:
                continue
            if review["reason"].startswith("Alternative versions") or review["id"] in self._incomplete:
                continue
            art = names.Artwork(review["title"], review["year"] or None, "poster")
            try:
                folder, _, _ = self.destination(review["kind"], art, self.library(review["kind"]))
            except Exception as error:
                self._problem(review["kind"], error)
                continue
            if folder:
                try:
                    self.file_review(review["id"], folder)
                except (OSError, Refused) as error:
                    self.log(f"Could not file review {review['id']}: {error}", "warning")

    # -- folder names -----------------------------------------------------

    def sync(self):
        """Compare asset folders with the library and list proposed renames."""
        with self._doing("Checking folder names"):
            for kind in KINDS:
                try:
                    lib = self.library(kind, fresh=True)
                    proposals = self._plan(kind, lib, self.folders(kind))
                except Exception as error:
                    self._problem(kind, error)
                    continue
                self.problems.pop(kind, None)
                self.store.replace_pending(kind, proposals)
            waiting = self.store.one(
                "select count(*) n from renames where status='pending'")["n"]
            self.last_sync = self.s.now().strftime("%Y-%m-%d %H:%M")
            self.log(f"Checked folder names: {waiting} rename(s) waiting for approval")
            self.retry_reviews()
            self.clean_up()

    def _plan(self, kind, lib, present):
        links = {r["item"]: r["folder"] for r in
                 self.store.all("select * from links where kind=?", kind)}
        plans, claimed = [], set()

        def propose(source, item, reason, certain):
            plans.append(dict(item=item.id, source=source, target=item.folder,
                              reason=reason, certain=certain))

        for item in lib.items:
            if item.folder in present:
                old = links.get(item.id)
                if len(lib.by_folder[item.folder]) == 1 and old != item.folder:
                    # Renamed outside this app, for example by hand.
                    if old and old not in present and (
                            self.s.report_only or not self._folder_moved(kind, old, item.folder)):
                        continue  # the link still names the old folder, so this is tried again
                    self.store.run("insert or replace into links values (?,?,?)",
                                   kind, item.id, item.folder)
                continue
            # The name changed since this artwork was last seen matching.
            old = links.get(item.id)
            if old and old in present and old not in lib.by_folder:
                propose(old, item, "renamed in " + ("Sonarr" if kind == "tv" else "Radarr"), True)
                claimed.add(old)

        for folder in present:
            if folder in lib.by_folder or folder in claimed:
                continue
            f = names.parse_folder(folder)
            if f.year is None or f.edition:
                continue
            match = lib.match(f.title, f.year, f.tmdb)
            if match.item:
                propose(folder, match.item, match.reason, True)
                continue
            for item in match.suggestions:
                # Movies are remade under the same title far more than shows.
                if kind == "movies" and abs(item.year - f.year) > 1:
                    continue
                propose(folder, item, match.reason, False)

        targets = {}
        for p in plans:
            if p["certain"]:
                targets.setdefault(p["target"], []).append(p)
        result = []
        for p in plans:
            if p["target"] in present:
                continue  # never merge into an existing folder
            if len(targets.get(p["target"], [])) > (1 if p["certain"] else 0):
                p = dict(p, certain=False, reason="more than one folder could be this title")
            result.append(p)
        return result

    def approve(self, ids):
        """Rename the chosen folders; returns (renamed, messages)."""
        with self._doing("Renaming folders"):
            self.check_can_write()
            renamed, messages = 0, []
            for number, rename_id in enumerate(ids, 1):
                self.activity = f"Renaming folder {number} of {len(ids)}"
                row = self.store.one(
                    "select * from renames where id=? and status='pending'", rename_id)
                if not row:
                    messages.append("A rename in your selection is no longer needed.")
                    continue
                try:
                    self._rename(row["kind"], row["source"], row["target"])
                except Refused as error:
                    if self.s.is_quiet():
                        raise
                    messages.append(str(error))
                    self.log(f"Could not rename {row['source']}: {error}", "warning")
                    continue
                except (OSError, ValueError) as error:
                    message = f"Could not rename {row['source']}: {error}"
                    self.log(message, "warning")
                    messages.append(message)
                    continue
                # If backups couldn't follow, remember the old name so the next check tries again.
                moved = self._folder_moved(row["kind"], row["source"], row["target"])
                self.store.run("insert or replace into links values (?,?,?)",
                               row["kind"], row["item"], row["target"] if moved else row["source"])
                self.store.run("delete from renames where kind=? and (source=? or target=?)",
                               row["kind"], row["source"], row["target"])
                self.log(f"Renamed {row['kind']}: {row['source']} -> {row['target']}")
                renamed += 1
            return renamed, messages

    def dismiss(self, ids):
        for rename_id in ids:
            self.store.run("update renames set status='dismissed' where id=?", rename_id)

    def restore_dismissed(self, kind):
        self.store.run("update renames set status='pending' where status='dismissed' and kind=?", kind)

    def _folder_moved(self, kind, old, new):
        """Keep backups and ignored findings with a renamed folder."""
        try:
            self.store.folder_moved(kind, old, new)
            root = self.replaced_dir / kind
            if root.is_dir():
                target = root / new
                for source in [p for p in root.iterdir() if names.nfc(p.name) == old and p.is_dir()]:
                    if not os.path.lexists(target):
                        os.rename(source, target)
                        continue
                    for path in list(source.iterdir()):
                        if not os.path.lexists(target / path.name):
                            os.rename(path, target / path.name)
            return True
        except OSError as error:
            self.log(f"Could not move saved backups for {old}, will try again: {error}", "warning")
            return False

    def _rename(self, kind, source, target):
        self.check_can_write()
        present = self.folders(kind)
        if source not in present:
            raise Refused("the folder no longer exists")
        if target in present:
            raise Refused("a folder with the new name already exists")
        root = self.s.assets / kind
        old, new = root / present[source], root / names.safe_folder(target)
        if not os.path.lexists(new):
            self.check_can_write()
            os.rename(old, new)
            return
        # The disk sees both names as one folder, for example a change of case.
        temporary = root / f".renaming {old.name}"
        if os.path.lexists(temporary):
            raise Refused(f"a temporary folder is in the way: {temporary.name}")
        self.check_can_write()
        os.rename(old, temporary)
        try:
            if os.path.lexists(new):
                raise Refused("a file or folder with the new name already exists")
            os.rename(temporary, new)
        except (OSError, Refused):
            os.rename(temporary, old)
            raise
