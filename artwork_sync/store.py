from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from .names import nfc

SCHEMA = """
create table if not exists links (
  kind text, item text, folder text, primary key (kind, item));
create table if not exists renames (
  id integer primary key autoincrement, kind text, item text, source text, target text,
  reason text, certain integer, status text default 'pending',
  unique (kind, source, target));
create table if not exists reviews (
  id integer primary key autoincrement, kind text, title text, title_key text, year integer,
  reason text, suggestion text, created text, unique (kind, title_key, year));
create table if not exists review_files (
  review integer, role text, path text, primary key (review, role));
create table if not exists log (
  id integer primary key, at text, level text, message text);
create table if not exists ignored_health (label text, path text, primary key(label,path));
create table if not exists restored (live text primary key);
create table if not exists failures (path text primary key, reason text, at text);
create table if not exists queue (id integer primary key autoincrement, payload text);
create table if not exists intake (path text primary key, signature text, position integer,
  errors integer, attempts integer, retry real);
create table if not exists state (name text primary key, value text);
"""


class Store:
    def __init__(self, path: Path):
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock, self._db:
            self._db.executescript(SCHEMA)
            self._db.execute("begin immediate")
            for table in ("reviews", "renames"):
                sql = self._db.execute("select sql from sqlite_master where name=?", (table,)).fetchone()[0]
                if "autoincrement" not in sql.lower():
                    self._db.execute(f"alter table {table} rename to previous")
                    self._db.execute(sql.replace("id integer primary key", "id integer primary key autoincrement"))
                    self._db.execute(f"insert into {table} select * from previous")
                    self._db.execute("drop table previous")
            if "revision" not in [r[1] for r in self._db.execute("pragma table_info(reviews)")]:
                self._db.execute("alter table reviews add column revision integer default 0")
            self._db.execute("""create trigger if not exists review_changed after insert on review_files
                begin update reviews set revision=revision+1 where id=new.review; end""")

    def all(self, sql, *args):
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def one(self, sql, *args):
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def run(self, sql, *args):
        with self._lock, self._db:
            return self._db.execute(sql, args).lastrowid

    def state(self, name):
        row = self.one("select value from state where name=?", name)
        return row["value"] if row else ""

    def set_state(self, name, value):
        self.run("insert or replace into state values (?,?)", name, value)

    def folder_moved(self, kind, old, new):
        """Carry ignored findings, and the last report, over to a folder's new name."""
        old, new = f"{kind}/{old}", f"{kind}/{new}"

        def moved(path):
            plain = nfc(path)
            return new + plain[len(old):] if plain == old or plain.startswith(old + "/") else path

        with self._lock, self._db:
            for label, path in self._db.execute("select label,path from ignored_health").fetchall():
                if moved(path) != path:
                    self._db.execute("insert or ignore into ignored_health values (?,?)", (label, moved(path)))
                    self._db.execute("delete from ignored_health where label=? and path=?", (label, path))
            row = self._db.execute("select value from state where name='health'").fetchone()
            if row:
                report = json.loads(row["value"])
                report["issues"] = {label: [moved(p) for p in paths]
                                    for label, paths in report["issues"].items()}
                self._db.execute("update state set value=? where name='health'", (json.dumps(report),))

    def replace_pending(self, kind, proposals):
        """Swap in a fresh list, leaving dismissed proposals dismissed."""
        with self._lock, self._db:
            fresh = {(p["source"], p["target"], p["item"], p["certain"], p["reason"]) for p in proposals}
            for row in self._db.execute(
                    "select * from renames where kind=? and status='pending'", (kind,)).fetchall():
                if (row["source"], row["target"], row["item"], row["certain"], row["reason"]) not in fresh:
                    self._db.execute("delete from renames where id=?", (row["id"],))
            for p in proposals:
                self._db.execute(
                    "insert into renames (kind,item,source,target,reason,certain) "
                    "values (?,?,?,?,?,?) on conflict (kind,source,target) do update "
                    "set item=excluded.item, reason=excluded.reason, certain=excluded.certain",
                    (kind, p["item"], p["source"], p["target"], p["reason"], int(p["certain"])))
