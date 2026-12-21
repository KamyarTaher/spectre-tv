"""Map source entries to stable public IDs. Swap complete snapshots on rescan."""

from dataclasses import dataclass
import difflib
import hashlib
import logging
from pathlib import Path
import threading
import unicodedata
import re

from .sources import Entry, Source
from .sources.base import file_identity
from . import tv_catalog, tv_stream_media


def norm(name):
    plain = unicodedata.normalize("NFKD", name or "")
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in plain if not unicodedata.combining(c)).casefold()))


def identifier(text):
    return hashlib.sha256(text.encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Snapshot:
    entries: dict[str, Entry]
    groups: dict[str, list[tuple[str, Entry]]]
    parents: dict[str, str]

    def group(self, key):
        if key in self.groups:
            return key
        if key not in self.parents:
            raise FileNotFoundError
        return self.parents[key]

    def next_episode(self, key):
        entry = self.entries.get(key)
        if not entry or entry.media_type != "tv":
            return None
        for candidate, other in self.groups[self.parents[key]]:
            if (other.season, other.episode) > (entry.season, entry.episode):
                return dict(id=candidate, season=other.season, episode=other.episode, title=other.title)
        return None


def summarize(members, progress):
    """Continue the last unfinished episode or advance to the following episode."""
    latest = max(range(len(members)), key=lambda i: progress.get(members[i][0], {}).get("updated", 0))
    recent = progress.get(members[latest][0], {})
    index = latest
    if recent.get("ended") and latest + 1 < len(members):
        index += 1
    key, entry = members[index]
    state = progress.get(key, {})
    return dict(play_id=key, season=entry.season, episode=entry.episode,
                position=0 if state.get("ended") else state.get("position", 0),
                duration=state.get("duration", 0), ended=bool(state.get("ended")),
                updated=recent.get("updated", 0))


class Library:
    def __init__(self, source: Source, db, *, metadata=False):
        self.source = source
        self.db = db
        self.metadata = db.metadata() if metadata else {}
        self.changed = threading.Event()
        self._scan_lock = threading.Lock()
        self.scan()

    def scan(self):
        with self._scan_lock:
            entries, groups, parents = {}, {}, {}
            for entry in self.source.scan():
                key = identifier("file:" + entry.key)
                if key in entries:
                    raise ValueError("Duplicate source key")
                group = key
                if entry.media_type == "tv":
                    group = identifier(f"tv:{norm(entry.title)}:{entry.year}:{entry.tmdb_id}")
                entries[key] = entry
                groups.setdefault(group, []).append((key, entry))
                parents[key] = group
            for members in groups.values():
                members.sort(key=lambda m: (m[1].season, m[1].episode, m[0]))
            self.snapshot = Snapshot(entries, groups, parents)
            return len(entries)

    def refresh(self, settings, stop):
        while not stop.is_set():
            if settings.tmdb_key:
                tv_catalog.enrich(self, settings.tmdb_key, stop)
            requested = self.changed.wait(settings.scan_interval or None)
            if stop.is_set():
                return
            if requested:
                self.changed.clear()
                continue
            try:
                self.scan()
            except (OSError, ValueError):
                logging.getLogger(__name__).warning("Rescan failed. Keeping previous library.")

    def resolve(self, key):
        entry = self.snapshot.entries.get(key)
        if entry is None:
            raise FileNotFoundError
        path = self.source.resolve(entry)
        if not isinstance(path, Path) or not path.is_absolute():
            raise FileNotFoundError
        return path

    def _specs(self, key, entry, summaries):
        # Bulk browse uses scan-time stat tuples. Recheck a single title on detail or
        # when an adapter doesn't supply identities and there are cached specs to show.
        if summaries is not None and not summaries:
            return None
        identity = entry.identity
        if summaries is None or identity is None:
            try:
                identity = file_identity(self.resolve(key).stat())
            except OSError:
                return None
        cache_key = tv_stream_media.probe_key(identity)
        if summaries is None:
            summaries = self.db.probe_specs(cache_key)
        return summaries.get(cache_key)

    def cards(self, target=None):
        snapshot = self.snapshot
        saved, progress = self.db.state()
        groups = snapshot.groups
        if target is not None:
            group = snapshot.group(target)
            groups = {group: groups[group]}
        summaries = self.db.probe_specs() if target is None else None
        result = []
        for group, members in groups.items():
            entry = members[0][1]
            meta = self.metadata.get(group, ({}, 0))[0]
            # An explicit episode overrides the series' continue-watching selection.
            selected = [(target, snapshot.entries[target])] if target in snapshot.entries else members
            card = dict(id=group, title=entry.title, year=entry.year, media_type=entry.media_type,
                        tmdb_id=entry.tmdb_id, in_watchlist=group in saved, saved=saved.get(group, 0),
                        added=max(m.modified for _, m in members), count=len(members),
                        **summarize(selected, progress))
            key = card["play_id"]
            if summary := self._specs(key, snapshot.entries[key], summaries):
                card["specs"] = summary
            for field in ("tmdb_id", "overview", "backdrop", "poster"):
                if field in meta:
                    card[field] = meta[field]
            if target and entry.media_type == "tv":
                if following := snapshot.next_episode(key):
                    card["next_episode"] = following
                card["episodes"] = [
                    dict(id=key, season=e.season, episode=e.episode, progress=progress.get(key))
                    for key, e in members
                ]
            result.append(card)
        return sorted(result, key=lambda c: (c["title"].casefold(), c["year"] or 0))

    def search(self, query):
        words = norm(query).split()
        titles = [(card, norm(f"{card['title']} {card['year'] or ''}")) for card in self.cards()]
        found = [card for card, title in titles if all(word in title for word in words)]
        # Nothing holds the words as typed: accept a typing error in the longer ones.
        return found or [card for card, title in titles if words and all(
            word in title or len(word) >= 4 and difflib.get_close_matches(word, title.split(), 1, .75) for word in words)]
