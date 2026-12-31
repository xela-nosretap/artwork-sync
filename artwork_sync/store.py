from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
create table if not exists links (
  kind text, item text, folder text, primary key (kind, item));
create table if not exists renames (
  id integer primary key, kind text, item text, source text, target text,
  reason text, certain integer, status text default 'pending',
  unique (kind, source, target));
create table if not exists reviews (
  id integer primary key, kind text, title text, title_key text, year integer,
  reason text, suggestion text, created text, unique (kind, title_key, year));
create table if not exists review_files (
  review integer, role text, path text, primary key (review, role));
create table if not exists log (
  id integer primary key, at text, level text, message text);
create table if not exists state (name text primary key, value text);
"""


class Store:
    def __init__(self, path: Path):
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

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

    def replace_pending(self, kind, proposals):
        """Swap in a fresh list, leaving dismissed proposals dismissed."""
        with self._lock, self._db:
            fresh = {(p["source"], p["target"]) for p in proposals}
            for row in self._db.execute(
                    "select * from renames where kind=? and status='pending'", (kind,)).fetchall():
                if (row["source"], row["target"]) not in fresh:
                    self._db.execute("delete from renames where id=?", (row["id"],))
            for p in proposals:
                self._db.execute(
                    "insert into renames (kind,item,source,target,reason,certain) "
                    "values (?,?,?,?,?,?) on conflict (kind,source,target) do update "
                    "set item=excluded.item, reason=excluded.reason, certain=excluded.certain",
                    (kind, p["item"], p["source"], p["target"], p["reason"], int(p["certain"])))
