"""The music library of PhotoTag: playlists in Navidrome (docs/spec/videos.md, 10.2, and
docs/spec/music-tags.md).

- NAVIDROME_PLAYLIST («PhotoTag»): the general library.
- «PhotoTag – <tag>» (or with «-»): a music tag («Emotivo», «Sevillanas», «Navidad»…).
  A song may be in several. Event types use the tags linked to them (`EventTypeMusicTag`)
  or, without any, the playlist with their own name, as before tags existed.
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
    """Case-, dash- and space-insensitive form of a playlist, tag or event type name."""
    name = re.sub(r"[‐-―−]", "-", name or "")  # every kind of dash
    return re.sub(r"\s+", " ", name).strip().casefold()


def tag_playlist_name(tag_name):
    """«PhotoTag – Emotivo»: the playlist of a music tag."""
    return f"{settings.NAVIDROME_PLAYLIST} – {tag_name}"


@dataclass
class Library:
    available: bool
    general: list = field(default_factory=list)
    shareable: list = field(default_factory=list)
    by_tag: dict = field(default_factory=dict)  # normalized tag name → [Song]
    tag_labels: dict = field(default_factory=dict)  # normalized tag name → playlist suffix
    playlist_ids: dict = field(default_factory=dict)  # normalized playlist name → id

    @property
    def by_type(self):
        """The tag playlists (before tags, one per event type): kept for older callers."""
        return self.by_tag

    def songs_with(self, tags):
        """Songs that have every one of `tags` (normalized names), in playlist order."""
        tags = [tag for tag in tags if tag]
        if not tags or any(tag not in self.by_tag for tag in tags):
            return []
        rest = [{song.id for song in self.by_tag[tag]} for tag in tags[1:]]
        return [song for song in self.by_tag[tags[0]] if all(song.id in ids for ids in rest)]

    def songs_for_type(self, event_type):
        """Music for an event type: songs with all its tags, else with the first one, else
        its own playlist («PhotoTag – Cumpleaños», as before tags existed)."""
        if event_type is None:
            return []
        return self.tagged(event_type_tags(event_type), own_names(event_type))

    def tagged(self, tags, fallback=()):
        """Songs with every tag, else with the first one, else in the first `fallback`
        playlist that has songs."""
        found = self.songs_with(tags) or self.songs_with(tags[:1])
        for name in fallback:
            if found:
                break
            found = self.by_tag.get(name, [])
        return found

    def tags_of(self, song_id):
        """Normalized names of the tags a song is in."""
        return [tag for tag, songs in self.by_tag.items() if any(s.id == song_id for s in songs)]

    def find(self, song_id):
        """(Song, kind) if the song is in a configured playlist, else None."""
        for song in self.general:
            if song.id == song_id:
                return song, GENERAL
        for songs in self.by_tag.values():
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
    tag_pattern = re.compile(rf"^{re.escape(general_name)}\s*-\s*(.+)$") if general_name else None
    library = Library(available=True)
    for playlist in client.playlists():
        raw = playlist.get("name") or ""
        name = normalize(raw)
        if not name:
            continue
        library.playlist_ids[name] = str(playlist["id"])
        if name == general_name:
            library.general = client.playlist(playlist["id"])
        elif shareable_name and name == shareable_name:
            library.shareable = client.playlist(playlist["id"])
        elif tag_pattern and (match := tag_pattern.match(name)):
            tag = match.group(1)
            library.by_tag[tag] = client.playlist(playlist["id"])
            label = re.split(r"\s*[‐-―−-]\s*", raw, maxsplit=1)
            library.tag_labels[tag] = label[1].strip() if len(label) > 1 else tag
    return library


def _cache_key():
    """The library's cache key, with the last change PhotoTag made to its playlists: the
    worker changes them, but the web has a cache of its own."""
    from videos.models import VideoSettings

    changed = VideoSettings.objects.filter(pk=1).values_list("music_changed_at", flat=True).first()
    return f"{CACHE_KEY}:{changed.timestamp() if changed else 0}"


def library(client=None):
    """The configured playlists, or Library(available=False) without Navidrome."""
    key = _cache_key()
    cached = cache.get(key)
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
        cache.set(key, result, FAILURE_CACHE_SECONDS)
        return result
    cache.set(key, result, settings.NAVIDROME_CACHE_SECONDS)
    return result


LICENCE_HINT = re.compile(r"\bCC0?\b|creativecommons|public domain|jamendo", re.IGNORECASE)


def licence_in(comment):
    """The licence a song's comment tag carries («CC BY-SA 4.0 · https://… · Jamendo 12»),
    or "" when the comment is something else."""
    comment = (comment or "").strip()
    return comment[:120] if LICENCE_HINT.search(comment) else ""


def forget():
    """Drop the cached library (after PhotoTag changed a playlist), in every process."""
    from django.utils import timezone

    from videos.models import VideoSettings

    cache.delete(_cache_key())
    VideoSettings.load()
    VideoSettings.objects.filter(pk=1).update(music_changed_at=timezone.now())


# ---------------------------------------------------------------------------
# Tags of event types and videos
# ---------------------------------------------------------------------------


def event_type_tags(event_type):
    """Normalized tag names of an event type, by preference. Without linked tags, its own
    name (and English name): the playlist «PhotoTag – Navidad» of earlier versions."""
    from videos.models import EventTypeMusicTag

    if event_type is None:
        return []
    links = EventTypeMusicTag.objects.filter(event_type=event_type, tag__active=True)
    names = [normalize(link.tag.name) for link in links.select_related("tag")]
    return names or own_names(event_type)


def own_names(event_type):
    """The playlist names an event type had before tags: its name and English name."""
    if event_type is None:
        return []
    return [normalize(name) for name in (event_type.name, event_type.name_en) if name]


def video_tags(event_type):
    """Tags of a video's music: its event type's, or VIDEO_PERSON_MUSIC_TAGS for a
    person's video («Emotivo»)."""
    if event_type is not None:
        return event_type_tags(event_type)
    return [normalize(name) for name in settings.VIDEO_PERSON_MUSIC_TAGS]


def available_tags(found):
    """[(key, label)]: tags with songs for the chips, in the catalogue's order. A playlist
    made by hand with the «PhotoTag – » prefix is a tag too; inactive tags are left out."""
    from videos.models import MusicTag

    catalogue = {normalize(tag.name): tag for tag in MusicTag.objects.all()}
    rows = []
    for key, songs in found.by_tag.items():
        tag = catalogue.get(key)
        if not songs or (tag is not None and not tag.active):
            continue
        label = str(tag) if tag else found.tag_labels.get(key, key)
        rows.append((key, label, (tag.order, tag.name) if tag else (10_000, label.casefold())))
    rows.sort(key=lambda row: row[2])
    return [(key, label) for key, label, _order in rows]


def choices_for(found, event_type=None):
    """[(group label, [Song])] for the form: type's music, library, shareable music."""
    groups = []
    typed = found.songs_for_type(event_type)
    if typed:
        groups.append((_("Para «%(type)s»") % {"type": event_type}, typed))
    if found.general:
        groups.append((_("Biblioteca"), found.general))
    # Songs only in a tag (added by hand in Navidrome) can be found too; search() lists
    # each song once, under its first group.
    for key, songs in found.by_tag.items():
        if songs:
            groups.append((found.tag_labels.get(key, key), songs))
    if found.shareable:
        groups.append((_("Música para compartir"), found.shareable))
    return groups


def automatic_song(
    found, event_type, natural_seconds, avoid_id=None, rng=random, tags=None, exclude=()
):
    """A song for a video of about `natural_seconds`, or None if there is no music.

    Songs with all the tags of the video (its event type's, or a person's), else with the
    first one, else the general playlist (the shareable one only when it is the only one
    with songs). Among the closest in length, at random, avoiding the song used last for
    the same source. `exclude`: ids that failed to download, never chosen again.
    """
    wanted = [normalize(tag) for tag in tags] if tags else video_tags(event_type)
    pool = found.tagged(wanted, own_names(event_type)) or found.general
    if not pool and not any(found.by_tag.values()):
        pool = found.shareable
    pool = [song for song in pool if song.id not in exclude]
    if not pool:
        return None
    if avoid_id and len(pool) > 1:
        pool = [song for song in pool if song.id != avoid_id]
    closest = sorted(pool, key=lambda song: (abs(song.duration - natural_seconds), song.id))
    return rng.choice(closest[:AUTO_CLOSEST])


SEARCH_PAGE = 20


def search(found, query="", event_type=None, page=1, pinned=None, tags=None):
    """(rows, has_more): songs matching `query` by title or artist and having every tag
    in `tags` (the chips), 20 per page.

    rows are (song, group label, [tag labels]). The type's music comes first, then the
    general playlist, then the tags and the shareable one; a song is listed once.
    `pinned` (the song chosen in the form) always opens the first page.
    """
    from catalog.services.names import matches

    seen, ordered = set(), []
    for label, songs in choices_for(found, event_type):
        for song in songs:
            if song.id not in seen:
                seen.add(song.id)
                ordered.append((song, label))
    if tags:
        wanted = {song.id for song in found.songs_with(tags)}
        ordered = [row for row in ordered if row[0].id in wanted]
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
    labels = dict(available_tags(found))
    rows = [
        (song, label, [labels[t] for t in found.tags_of(song.id) if t in labels])
        for song, label in rows
    ]
    return rows, start + SEARCH_PAGE < len(ordered)


def _all_rows(found, event_type):
    for label, songs in choices_for(found, event_type):
        for song in songs:
            yield song, label
