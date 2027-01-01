"""Read-only asset checks and version-checked recovery actions."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from collections import defaultdict

from PIL import Image

from . import names
from .service import KINDS, Refused

ROLE = r"poster|background|logo|square_art|Season\d{2,}(?:_background)?|S\d{2,}E\d{2,}"
BACKUP = re.compile(rf"({ROLE})\.(\d{{8}}-\d{{6}})(?:\.[0-9a-f]{{32}})?\.webp")


def inspect_folder(folder, kind, issues):
    roles = set()
    images = 0
    entries = [p for p in folder.iterdir() if not p.name.startswith((".", "@"))]
    if not entries:
        issues["Empty folders"].append(f"{kind}/{folder.name}")
        return 0
    for path in entries:
        label = f"{kind}/{folder.name}/{path.name}"
        if path.is_symlink() or not path.is_file():
            issues["Nested folders or links"].append(label)
            continue
        if path.suffix.lower() not in names.IMAGE_EXTENSIONS:
            if path.suffix.lower() in (".avif", ".gif", ".tiff", ".bmp", ".heic", ".svg"):
                issues["Unsupported format"].append(label)
            continue
        images += 1
        role = path.stem
        if not re.fullmatch(ROLE, role) or (kind == "movies" and role.startswith("S")):
            issues["Unexpected image names"].append(label)
        else:
            if role in roles:
                issues["Duplicate roles"].append(label)
            roles.add(role)
        try:
            with Image.open(path, formats=names.IMAGE_FORMATS) as image:
                image.load()
                w, h = image.size
                if image.format not in ("JPEG", "PNG", "WEBP"):
                    issues["Unsupported format"].append(label)
                if ((role == "poster" or re.fullmatch(r"Season\d+", role)) and w > h
                        or role.endswith("background") and h > w
                        or role == "square_art" and w != h):
                    issues["Unexpected dimensions"].append(f"{label} ({w} × {h})")
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            issues["Unreadable images"].append(label)
    if "poster" not in roles:
        issues["Missing main posters"].append(f"{kind}/{folder.name}")
    return images


def health_report(store):
    """Apply preferences to the last completed scan without changing its raw data."""
    report = json.loads(store.state("health") or "{}")
    if not report:
        return report
    hidden = {tuple(row) for row in store.all("select label,path from ignored_health")}
    active, ignored = defaultdict(list), defaultdict(list)
    for label, paths in report["issues"].items():
        for path in paths:
            group = ignored if (label, path) in hidden else active
            group[label].append(path)
    report.update(issues=active, ignored=ignored, count=sum(map(len, active.values())))
    return report


def change_ignore(store, label, path, action):
    report = json.loads(store.state("health") or "{}")
    if path not in report.get("issues", {}).get(label, []):
        raise Refused("This finding is no longer in the latest scan.")
    if action == "ignore":
        store.run("insert or ignore into ignored_health values (?,?)", label, path)
        return "Finding ignored."
    if action == "unignore":
        store.run("delete from ignored_health where label=? and path=?", label, path)
        return "Finding restored."
    raise Refused("Unknown health action.")


def scan(service):
    issues = defaultdict(list)
    images = folders = 0
    for kind in KINDS:
        try:
            lib = service._loader(kind, service.s)
        except Exception:
            lib = None
            issues["Library check unavailable"].append(kind)
        root = service.s.assets / kind
        for folder in sorted(root.iterdir()):
            if folder.name.startswith((".", "@")) or folder.is_symlink() or not folder.is_dir():
                continue
            folders += 1
            service.health_progress = f"Checking artwork · {folders} folders · {images} images"
            name = names.nfc(folder.name)
            parsed = names.parse_folder(name)
            if lib and name not in lib.by_folder and parsed.year and not parsed.edition:
                if not lib.match(parsed.title, parsed.year, parsed.tmdb).item:
                    issues["No certain library match"].append(f"{kind}/{name}")
            try:
                images += inspect_folder(folder, kind, issues)
            except OSError:
                issues["Unreadable folders"].append(f"{kind}/{name}")
    result = dict(at=service.s.now().strftime("%Y-%m-%d %H:%M"), timestamp=time.time(),
                  images=images, folders=folders, issues=issues, count=sum(map(len, issues.values())))
    service.store.set_state("health", json.dumps(result))
    service.log(f"Health check: {images} images, {result['count']} findings")
    return result


def schedule(service, manual=False):
    with service.health_lock:
        if service.health_progress:
            return "Health check already running."
        if not manual and time.time() < service.health_due:
            return
        service.health_progress = "Starting health check"

    def run():
        try:
            scan(service)
            service.health_due = time.time() + 7 * 86400
        except Exception as error:
            service.health_due = time.time() + 3600
            service.log(f"Health check failed: {error}", "warning")
        finally:
            service.health_progress = ""

    threading.Thread(target=run, name="health", daemon=True).start()
    return "Health check started."


def inventory_files(service, action):
    root = service.replaced_dir if action == "restore" else service.failed_dir
    for path in root.glob("*/*/*"):
        kind, folder, name = path.relative_to(root).parts
        if kind not in KINDS or names.is_litter(name) or any(p.is_symlink() for p in (path, path.parent, path.parent.parent)):
            continue
        match = BACKUP.fullmatch(name)
        if action == "restore" and not match:
            continue
        try:
            if not path.is_file():
                continue
            yield path, kind, folder, match
        except OSError:
            continue


def inventory(service, action):
    for path, kind, folder, match in inventory_files(service, action):
        try:
            stat = path.stat()
        except OSError:
            continue
        version = f"{path}:{stat.st_mtime_ns}:{stat.st_size}:{stat.st_ino}"
        if action == "restore":
            current = service.s.assets / kind / folder / f"{match[1]}.webp"
            try:
                live = current.lstat()
                version += f":{live.st_ino}:{live.st_mtime_ns}:{live.st_size}"
            except FileNotFoundError:
                pass
        key = hashlib.sha256(version.encode()).hexdigest()
        yield key, path, kind, folder, match, stat.st_mtime


def live_id(service, kind, folder, role):
    """Identify the current image. This survives a folder rename."""
    try:
        live = (service.s.assets / kind / folder / f"{role}.webp").lstat()
    except OSError:
        return None
    return f"{kind}:{role}:{live.st_mtime_ns}:{live.st_size}"


def restorable(service, entries):
    """The newest backup of each image in one folder, without images already put back.

    Restoring an image backs up the one it replaced, so without that check
    a second go would bring back the artwork that was just undone.
    """
    newest = {}
    for entry in sorted(entries, key=lambda e: e[5], reverse=True):
        newest.setdefault(entry[4][1], entry)
    done = {row["live"] for row in service.store.all("select live from restored")}
    return [e for role, e in sorted(newest.items()) if live_id(service, *e[2:4], role) not in done]


def restore_entry(service, entry):
    _, path, kind, folder, match, _ = entry
    target = service.s.assets / kind / names.safe_folder(folder)
    if target.is_symlink() or not target.is_dir():
        raise Refused("Original folder missing or renamed. Check the destination manually.")
    role = match[1]
    if (target / f"{role}.webp").is_symlink():
        raise Refused("Cannot restore over a symbolic link.")
    service._save(kind, folder, role, service.to_webp(path.read_bytes()))
    live = live_id(service, kind, folder, role)
    if live:
        service.store.run("insert or ignore into restored values (?)", live)
    return f"Restored {kind}/{folder}/{role}.webp"


def recover_all(service, keys):
    """Restore the chosen backups of one title. One bad image doesn't stop the rest."""
    with service.lock:
        service.check_can_write()
        wanted = set(keys)
        entries = [e for e in inventory(service, "restore") if e[0] in wanted]
        if not entries:
            raise Refused("Files changed or expired. Reload the page.")
        failed = []
        for entry in entries:
            # Stops here if Kometa's quiet time begins. The queue carries on afterwards.
            service.check_can_write()
            try:
                restore_entry(service, entry)
            except (Refused, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
                service.check_can_write()
                failed.append(entry[4][1])
                service.log(f"Could not restore {entry[2]}/{entry[3]}/{entry[4][1]}: {error}", "warning")
        message = f"Restored {len(entries) - len(failed)} image(s) for {entries[0][3]}."
        if failed:
            message += f" {len(failed)} could not be restored. Check Recent activity."
        if len(wanted) > len(entries):
            message += f" Skipped {len(wanted) - len(entries)} that had changed or expired."
        return message


def recover(service, action, key):
    with service.lock:
        service.check_can_write()
        entry = next((e for e in inventory(service, action) if e[0] == key), None)
        if not entry:
            raise Refused("File changed or expired. Reload the page.")
        _, path, kind, folder, match, _ = entry
        if action == "restore":
            return restore_entry(service, entry)
        # Each retry has its own directory so identical filenames cannot collide.
        directory = service.s.incoming / kind / key
        if directory.is_symlink() or (directory / path.name).exists():
            raise Refused("Retry destination already exists. Check incoming before retrying.")
        directory.mkdir(exist_ok=True)
        temporary = directory / (".copying-" + uuid.uuid4().hex)
        try:
            with temporary.open("xb") as out, path.open("rb") as src:
                shutil.copyfileobj(src, out)
            service.check_can_write()
            temporary.rename(directory / path.name)
            path.unlink()
        finally:
            temporary.unlink(missing_ok=True)
        service.store.run("delete from failures where path=?", str(path))
        return f"Returned {path.name} to incoming/{kind} for the next scan."
