"""The music library of PhotoTag: playlists in Navidrome (docs/spec/videos.md, 10.2).

- NAVIDROME_PLAYLIST («PhotoTag»): the general library.
- «PhotoTag – <event type>» (or with «-»): music for that type of event.
- NAVIDROME_PLAYLIST_SHAREABLE: Creative Commons music, shown apart and never chosen
  automatically unless it is the only one.

Lists are cached for 10 minutes; a failure is cached for a minute so a form does not
wait for Navidrome's timeout on every load.
"""

import logging
import random
import re
from dataclasses import dataclass, field

from django.conf import settings
from django.core.cache import cache
from django.utils.translation import gettext_lazy as _

from videos.services.subsonic import Client, Song, SubsonicError  # noqa: F401 (Song: re-exported)

logger = logging.getLogger("videos")

CACHE_KEY = "videos:music-library"
FAILURE_CACHE_SECONDS = 60
AUTO_CLOSEST = 3  # automatic music: random among the 3 songs closest in length

GENERAL, SHAREABLE, TYPE = "general", "shareable", "type"


def normalize(name):
    """Case-, dash- and space-insensitive form of a playlist or event type name."""
    name = re.sub(r"[‐-―−]", "-", name or "")  # every kind of dash
    return re.sub(r"\s+", " ", name).strip().casefold()


@dataclass
class Library:
    available: bool
    general: list = field(default_factory=list)
    shareable: list = field(default_factory=list)
    by_type: dict = field(default_factory=dict)  # normalized type name → [Song]

    def songs_for_type(self, event_type):
        if event_type is None:
            return []
        for name in (event_type.name, event_type.name_en):
            if name and normalize(name) in self.by_type:
                return self.by_type[normalize(name)]
        return []

    def find(self, song_id):
        """(Song, kind) if the song is in a configured playlist, else None."""
        for song in self.general:
            if song.id == song_id:
                return song, GENERAL
        for songs in self.by_type.values():
            for song in songs:
                if song.id == song_id:
                    return song, TYPE
        for song in self.shareable:
            if song.id == song_id:
                return song, SHAREABLE
        return None


def _load(client):
    general_name = normalize(settings.NAVIDROME_PLAYLIST)
    shareable_name = normalize(settings.NAVIDROME_PLAYLIST_SHAREABLE)
    type_pattern = re.compile(rf"^{re.escape(general_name)}\s*-\s*(.+)$") if general_name else None
    library = Library(available=True)
    for playlist in client.playlists():
        name = normalize(playlist.get("name"))
        if not name:
            continue
        if name == general_name:
            library.general = client.playlist(playlist["id"])
        elif shareable_name and name == shareable_name:
            library.shareable = client.playlist(playlist["id"])
        elif type_pattern and (match := type_pattern.match(name)):
            library.by_type[match.group(1)] = client.playlist(playlist["id"])
    return library


def library(client=None):
    """The configured playlists, or Library(available=False) without Navidrome."""
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached
    client = client or Client.from_settings()
    if not client.configured:
        return Library(available=False)
    try:
        result = _load(client)
    except SubsonicError as exc:
        logger.warning("event=navidrome_unavailable error=%s", exc)
        result = Library(available=False)
        cache.set(CACHE_KEY, result, FAILURE_CACHE_SECONDS)
        return result
    cache.set(CACHE_KEY, result, settings.NAVIDROME_CACHE_SECONDS)
    return result


def choices_for(found, event_type=None):
    """[(group label, [Song])] for the form: type playlist, library, shareable music."""
    groups = []
    typed = found.songs_for_type(event_type)
    if typed:
        groups.append((_("Para «%(type)s»") % {"type": event_type}, typed))
    if found.general:
        groups.append((_("Biblioteca"), found.general))
    if found.shareable:
        groups.append((_("Música para compartir"), found.shareable))
    return groups


def automatic_song(found, event_type, natural_seconds, avoid_id=None, rng=random):
    """A song for a video of about `natural_seconds`, or None if there is no music.

    The type's playlist if it has songs, else the general one (the shareable one only
    when it is the only playlist with songs). Among the closest in length, at random,
    avoiding the song used last for the same source.
    """
    pool = found.songs_for_type(event_type) or found.general
    if not pool and not any(found.by_type.values()):
        pool = found.shareable
    if not pool:
        return None
    if avoid_id and len(pool) > 1:
        pool = [song for song in pool if song.id != avoid_id]
    closest = sorted(pool, key=lambda song: (abs(song.duration - natural_seconds), song.id))
    return rng.choice(closest[:AUTO_CLOSEST])


SEARCH_PAGE = 20


def search(found, query="", event_type=None, page=1, pinned=None):
    """(rows, has_more): songs matching `query` by title or artist, 20 per page.

    rows are (song, group label). The type's playlist comes first, then the general one,
    then the shareable one; a song is listed once. `pinned` (the song chosen in the form)
    always opens the first page, so searching for something else does not lose it.
    """
    from catalog.services.names import matches

    seen, ordered = set(), []
    for label, songs in choices_for(found, event_type):
        for song in songs:
            if song.id not in seen:
                seen.add(song.id)
                ordered.append((song, label))
    if query.strip():
        ordered = [row for row in ordered if matches(query, row[0].title, row[0].artist)]
    pinned_row = None
    if pinned:
        pinned_row = next(
            ((s, label) for s, label in _all_rows(found, event_type) if s.id == pinned), None
        )
        ordered = [row for row in ordered if row[0].id != pinned]
    start = (max(1, page) - 1) * SEARCH_PAGE
    rows = ordered[start : start + SEARCH_PAGE]
    if pinned_row and page <= 1:
        rows = [pinned_row, *rows]
    return rows, start + SEARCH_PAGE < len(ordered)


def _all_rows(found, event_type):
    for label, songs in choices_for(found, event_type):
        for song in songs:
            yield song, label
