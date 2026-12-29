"""Shows and movies as Sonarr and Radarr know them (read only)."""
from __future__ import annotations

import json
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field

from . import names


@dataclass(frozen=True)
class Item:
    id: str  # stable ID, for example "tvdb:81189" or "tmdb:603"
    title: str
    year: int
    folder: str
    tmdb: int | None = None
    alternates: tuple[str, ...] = field(default=())


@dataclass(frozen=True)
class Match:
    item: Item | None = None
    reason: str = ""
    suggestions: tuple[Item, ...] = ()


class Library:
    def __init__(self, items):
        self.items = list(items)
        self.by_folder = defaultdict(list)
        self.by_id = {i.id: i for i in self.items}
        self._tmdb = {i.tmdb: i for i in self.items if i.tmdb}
        self._title = defaultdict(set)
        self._tiers = [defaultdict(set) for _ in range(3)]
        for n, item in enumerate(self.items):
            self.by_folder[item.folder].append(item)
            f = names.parse_folder(item.folder)
            pairs = {(item.title, item.year)}
            if f.year:
                pairs.add((f.title, f.year))
            for title, year in pairs:
                self._add(0, title, year, n)
                if names.without_region(title) != title:
                    self._add(1, names.without_region(title), year, n)
                if names.key(title):
                    self._title[names.key(title)].add(n)
            for title in item.alternates:
                for year in {y for _, y in pairs}:
                    self._add(2, title, year, n)

    def _add(self, tier, title, year, n):
        k = names.key(title)
        # Some titles include their own year, for example "Being Human (2011)".
        plain = names.key(names.parse_folder(title).title)
        for value in {k, plain} - {""}:
            self._tiers[tier][value, year].add(n)

    def match(self, title: str, year: int, tmdb: int | None = None) -> Match:
        """Return an item only when exactly one fits."""
        if tmdb and tmdb in self._tmdb:
            return Match(self._tmdb[tmdb], "same TMDB ID")
        k = names.key(title)
        reasons = ("same title and year", "same title without the country",
                   "alternative title")
        if k:
            for tier, reason in zip(self._tiers, reasons):
                hits = [self.items[n] for n in sorted(tier.get((k, year), ()))]
                if len(hits) == 1:
                    return Match(hits[0], reason)
                if hits:
                    return Match(None, "matches more than one title", tuple(hits))
        near = [self.items[n] for n in sorted(self._title.get(k, ()))]
        if near:
            return Match(None, "same title, different year", tuple(near))
        return Match(None, "not in the library")


def _get(url: str, api_key: str):
    request = urllib.request.Request(url, headers={"X-Api-Key": api_key})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def _folder(path: str) -> str:
    return names.safe_folder(path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1])


def _load(url: str, api_key: str, id_field: str, prefix: str) -> Library:
    items = []
    for raw in _get(url, api_key):
        ident, path = raw.get(id_field), raw.get("path")
        if not ident or not path:
            continue
        try:
            folder = _folder(path)
        except ValueError:
            continue
        # Alternative titles limited to one season don't name the whole show.
        alternates = [
            a.get("title") for a in raw.get("alternateTitles") or []
            if a.get("seasonNumber") in (None, -1)
            and a.get("sceneSeasonNumber") in (None, -1)
        ] + [raw.get("originalTitle")]
        items.append(Item(
            f"{prefix}:{ident}", raw.get("title") or folder, raw.get("year") or 0,
            folder, raw.get("tmdbId") or None, tuple(a for a in alternates if a)))
    if not items:
        # An empty answer is far more likely to be a fault than a real library.
        raise RuntimeError(f"no titles returned by {url}")
    return Library(items)


def load(kind: str, settings) -> Library:
    if kind == "tv":
        return _load(settings.sonarr_url + "/api/v3/series", settings.sonarr_key,
                     "tvdbId", "tvdb")
    return _load(settings.radarr_url + "/api/v3/movie", settings.radarr_key,
                 "tmdbId", "tmdb")
