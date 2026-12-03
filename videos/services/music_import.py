"""Tagged music for the videos (docs/spec/music-tags.md).

- Preview: Creative Commons songs from Jamendo, by tag, up to each tag's target.
- Download (worker): one at a time, tags written with ffmpeg (licence in the comment).
- Tag folders (worker, nightly): files copied to MUSIC_DIR/Etiquetas/<tag>/ join the tag.
- Linking (worker): once Navidrome has scanned a file, its id is saved and the song is
  added to the general playlist and to the playlists of its tags.

PhotoTag only adds songs to playlists on its own: a song it added that is no longer in a
playlist was removed by hand and is never added again. Files are never deleted unless an
administrator asks (`delete`).
"""

import json
import logging
import re
import shutil
import subprocess
import time
import unicodedata
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.services.names import name_key
from videos.models import ImportedSong, MusicImport, MusicTag, MusicTagAssignment, VideoJob
from videos.services import jamendo, music
from videos.services.subsonic import Client, SubsonicError

logger = logging.getLogger("videos")

Status = ImportedSong.Status
MIN_SECONDS, MAX_SECONDS = 60, 8 * 60
BYTES_PER_SECOND = 40_000  # mp32 (VBR ~320 kbps at most): to estimate before downloading
MAX_PAGES = 6  # per tag and query in one preview
PLAYLIST_CHUNK = 100
DURATION_TOLERANCE = 2.0
AUDIO_SUFFIXES = {".mp3", ".ogg", ".opus", ".flac", ".m4a", ".aac", ".wav"}
JAMENDO_FOLDER = "Jamendo"
TAG_FOLDER = "Etiquetas"


# ---------------------------------------------------------------------------
# Space and helpers
# ---------------------------------------------------------------------------


def used_bytes():
    """Space taken by the imported music (files PhotoTag keeps)."""
    rows = ImportedSong.objects.exclude(path="").exclude(status=Status.REJECTED)
    return rows.aggregate(total=Sum("size"))["total"] or 0


def free_bytes():
    return max(0, settings.MUSIC_IMPORT_MAX_BYTES - used_bytes())


def music_dir():
    return Path(settings.MUSIC_DIR)


def _safe(text, limit=80):
    """A file name part: no path separators, control or reserved characters."""
    text = unicodedata.normalize("NFC", str(text or ""))
    text = re.sub(r'[\x00-\x1f<>:"/\\|?*]', " ", text)
    text = " ".join(text.split()).strip(" .")
    return text[:limit].strip(" .") or "Desconocido"


def song_path(track):
    """Jamendo/<Artista>/<Artista> - <Título> [<id>].mp3, relative to MUSIC_DIR."""
    artist = _safe(track.artist)
    return f"{JAMENDO_FOLDER}/{artist}/{artist} - {_safe(track.title)} [{track.id}].mp3"


def comment(song):
    """«CC BY-SA 4.0 · https://creativecommons.org/… · Jamendo 123»: shown in the credits."""
    parts = [song.license_name, song.license_url]
    if song.jamendo_id:
        parts.append(f"Jamendo {song.jamendo_id}")
    return " · ".join(part for part in parts if part)


def tag_counts():
    """{tag pk: songs kept in it} (anything but deleted songs and lost assignments)."""
    rows = (
        MusicTagAssignment.objects.exclude(song__status=Status.REJECTED)
        .exclude(song__status=Status.CANDIDATE)
        .filter(removed_by_hand=False, remove_pending=False)
        .values("tag")
        .annotate(count=Count("song", distinct=True))
    )
    return {row["tag"]: row["count"] for row in rows}


def matching_tags(track_tags, tags):
    """PhotoTag tags whose Jamendo tags are among the track's: a song «happy» + «party»
    is Alegre and Festivo, whichever search found it."""
    words = {str(word).lower() for word in track_tags}
    return [tag for tag in tags if words & {str(word).strip().lower() for word in tag.jamendo_tags}]


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------


def accepted(track, licences=None):
    """Why a Jamendo track is not imported (a short code), or None if it is."""
    licences = licences or settings.MUSIC_IMPORT_LICENSES
    if not track.download_allowed or not track.download_url:
        return "download"
    if not track.licence.derivatives or track.licence.code not in licences:
        return "licence"
    if not MIN_SECONDS <= track.duration <= MAX_SECONDS:
        return "duration"
    return None


def _queries(tag):
    queries = []
    if tag.jamendo_tags:
        queries.append(("tags", {"tags": tuple(tag.jamendo_tags)}))
    if tag.jamendo_search:
        queries.append(("search", {"search": tag.jamendo_search}))
    return queries


def find_candidates(tag, wanted, client, more=False, seen=None, limit_bytes=None):
    """[(Track, [MusicTag])] for `tag`: up to `wanted` importable tracks not seen before.
    Moves the tag's offsets so «Buscar más» goes on from there."""
    seen = seen if seen is not None else set()
    known = set(ImportedSong.objects.exclude(jamendo_id=None).values_list("jamendo_id", flat=True))
    every_tag = list(MusicTag.objects.filter(active=True))
    found, budget = [], limit_bytes
    for key, query in _queries(tag):
        offset = tag.jamendo_offsets.get(key, 0) if more else 0
        for _page in range(MAX_PAGES):
            if len(found) >= wanted:
                break
            tracks, has_more = client.tracks(
                **query, instrumental=tag.instrumental_only, offset=offset
            )
            for track in tracks:
                if len(found) >= wanted:
                    has_more = True  # the rest of this page is for «Buscar más»
                    break
                offset += 1  # «Buscar más» goes on right after the last track looked at
                if track.id in known or track.id in seen or accepted(track):
                    continue
                if tag.instrumental_only and not track.instrumental:
                    continue
                size = int(track.duration * BYTES_PER_SECOND)
                if budget is not None and size > budget:
                    continue
                if budget is not None:
                    budget -= size
                seen.add(track.id)
                tags = matching_tags(track.tags, every_tag)
                if tag not in tags:
                    tags.insert(0, tag)
                found.append((track, tags))
            if not has_more:
                break
        tag.jamendo_offsets = {**tag.jamendo_offsets, key: offset}
    tag.save(update_fields=["jamendo_offsets"])
    return found


@transaction.atomic
def build_preview(user, tags=None, more=False, limit=None, client=None):
    """A new preview batch with the candidates for every active tag below its target (or
    `tags`). Earlier previews that were not confirmed are discarded."""
    client = client or jamendo.Client.from_settings()
    discard_previews()
    tags = list(tags) if tags is not None else list(MusicTag.objects.filter(active=True))
    batch = MusicImport.objects.create(requested_by=user)
    counts = tag_counts()
    seen, budget = set(), free_bytes()
    for tag in tags:
        if not _queries(tag):
            continue
        wanted = limit if limit is not None else tag.target - counts.get(tag.pk, 0)
        if wanted <= 0:
            continue
        for track, track_tags in find_candidates(tag, wanted, client, more, seen, budget):
            size = int(track.duration * BYTES_PER_SECOND)
            budget -= size
            song = ImportedSong.objects.create(
                source=ImportedSong.Source.JAMENDO,
                jamendo_id=track.id,
                batch=batch,
                title=track.title[:255],
                artist=track.artist[:255],
                album=track.album[:255],
                year=track.year,
                duration=track.duration,
                license_url=track.licence.url[:255],
                license_name=track.licence.name,
                source_tags=list(track.tags),
                download_url=track.download_url[:500],
                audio_url=track.audio_url[:500],
                page_url=track.page_url[:500],
                estimated_bytes=size,
            )
            MusicTagAssignment.objects.bulk_create(
                MusicTagAssignment(song=song, tag=each) for each in track_tags
            )
    return batch


def discard_previews():
    ImportedSong.objects.filter(status=Status.CANDIDATE).delete()
    MusicImport.objects.filter(status=MusicImport.Status.PREVIEW).update(
        status=MusicImport.Status.CANCELLED, finished_at=timezone.now()
    )


@transaction.atomic
def confirm(user, batch, song_ids):
    """Download the chosen candidates (the others are forgotten, not rejected)."""
    batch = MusicImport.objects.select_for_update().get(pk=batch.pk)
    if batch.status != MusicImport.Status.PREVIEW:
        raise ValidationError(_("Esta vista previa ya no está disponible."))
    chosen = {int(pk) for pk in song_ids}
    candidates = batch.songs.filter(status=Status.CANDIDATE)
    candidates.exclude(pk__in=chosen).delete()
    count = candidates.update(status=Status.DOWNLOADING)
    if not count:
        batch.status = MusicImport.Status.CANCELLED
        batch.finished_at = timezone.now()
        batch.save(update_fields=["status", "finished_at"])
        raise ValidationError(_("No has elegido ninguna canción."))
    batch.status = MusicImport.Status.QUEUED
    batch.save(update_fields=["status"])
    audit.log(user, "music.import_start", batch, songs=count)
    return count


def set_paused(batch, paused):
    status = MusicImport.Status.PAUSED if paused else MusicImport.Status.QUEUED
    allowed = (
        [MusicImport.Status.QUEUED, MusicImport.Status.RUNNING]
        if paused
        else [MusicImport.Status.PAUSED]
    )
    MusicImport.objects.filter(pk=batch.pk, status__in=allowed).update(status=status)


def progress(batch):
    """(done, total) of a batch: songs downloaded (or failed) out of those chosen."""
    songs = batch.songs.exclude(status=Status.CANDIDATE)
    total = songs.count()
    return total - songs.filter(status=Status.DOWNLOADING).count(), total


# ---------------------------------------------------------------------------
# Download (worker)
# ---------------------------------------------------------------------------


def write_tags(source, target, song):
    """Copy `source` to `target` with the song's tags (no re-encoding)."""
    metadata = {
        "title": song.title,
        "artist": song.artist,
        "album": song.album,
        "date": str(song.year or ""),
        "genre": ", ".join(song.source_tags[:3]),
        "comment": comment(song),
    }
    command = [settings.FFMPEG_PATH, "-y", "-v", "error", "-i", str(source), "-map", "0:a"]
    command += ["-c", "copy", "-map_metadata", "-1"]
    for key, value in metadata.items():
        if value:
            command += ["-metadata", f"{key}={value}"]
    command += ["-id3v2_version", "3", "-f", "mp3", str(target)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    if result.returncode != 0:
        raise OSError((result.stderr or "ffmpeg failed").strip()[:300])


def _fail(song, message):
    """Mark a song as failed. The message is kept in the app's language (the worker has no
    user language)."""
    song.status = Status.FAILED
    song.error = message[:500]
    song.save(update_fields=["status", "error", "updated_at"])
    logger.warning("event=music_import_failed song=%s error=%s", song.pk, message)


def download_song(song, client=None):
    """Download one song into the music folder, tagged. Never leaves a partial file."""
    with translation.override(settings.LANGUAGE_CODE):
        return _download_song(song, client or jamendo.Client.from_settings())


def _download_song(song, client):
    room = free_bytes()
    if room <= 0:
        return _fail(song, _("No cabe: la música importada ha llegado al espacio máximo."))
    relative = song_path(song_track(song))
    target = music_dir() / relative
    temporary = music_dir() / ".tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    raw = temporary / f"{song.jamendo_id or song.pk}.part"
    tagged = temporary / f"{song.jamendo_id or song.pk}.mp3"
    try:
        size = client.download(song.download_url, raw, room)
        write_tags(raw, tagged, song)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tagged), str(target))
    except (jamendo.JamendoError, OSError, subprocess.SubprocessError) as exc:
        tagged.unlink(missing_ok=True)
        return _fail(song, _("Descarga fallida: %(error)s") % {"error": exc})
    finally:
        raw.unlink(missing_ok=True)
    now = timezone.now()
    song.path = relative
    song.size = target.stat().st_size or size
    song.status = Status.WAITING
    song.error = ""
    song.waiting_since = song.next_try_at = now
    song.save()
    return song


def song_track(song):
    """What song_path() needs from a song row."""
    return jamendo.Track(
        id=song.jamendo_id or str(song.pk),
        title=song.title,
        artist=song.artist,
        album=song.album,
        year=song.year,
        duration=song.duration,
        licence=jamendo.Licence.from_url(song.license_url),
        download_url=song.download_url,
        download_allowed=True,
        audio_url=song.audio_url,
        page_url=song.page_url,
        instrumental=False,
    )


def download_next(client=None, pause=None):
    """Worker job: download the next song of the oldest batch. Waits while a video is being
    made (it would compete for the disk and the network)."""
    if VideoJob.objects.filter(status=VideoJob.Status.RUNNING).exists():
        return None
    batch = (
        MusicImport.objects.filter(
            status__in=[MusicImport.Status.QUEUED, MusicImport.Status.RUNNING]
        )
        .order_by("created_at", "pk")
        .first()
    )
    if batch is None:
        return None
    song = batch.songs.filter(status=Status.DOWNLOADING).order_by("pk").first()
    if song is None:
        batch.status = MusicImport.Status.DONE
        batch.finished_at = timezone.now()
        batch.save(update_fields=["status", "finished_at"])
        request_scan()
        return None
    if batch.status != MusicImport.Status.RUNNING:
        MusicImport.objects.filter(pk=batch.pk).update(status=MusicImport.Status.RUNNING)
    download_song(song, client)
    (pause or time.sleep)(settings.MUSIC_IMPORT_DELAY_SECONDS)
    return song


def request_scan(client=None):
    """Ask Navidrome to scan (only works if PhotoTag's user is an administrator; otherwise
    its periodic scan or folder watching finds the files)."""
    client = client or Client.from_settings()
    if not client.configured:
        return False
    try:
        client.start_scan()
    except SubsonicError as exc:
        logger.info("event=music_scan_not_started reason=%s", exc)
        return False
    return True


# ---------------------------------------------------------------------------
# Tag folders (worker, nightly)
# ---------------------------------------------------------------------------


def _probe_tags(path):
    """(title, artist, duration, comment) read from a file with ffprobe."""
    result = subprocess.run(
        [
            settings.FFPROBE_PATH,
            "-v",
            "error",
            "-show_entries",
            "format=duration:format_tags=title,artist,comment:stream_tags=title,artist,comment",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        raise OSError((result.stderr or "ffprobe failed").strip()[:300])
    data = json.loads(result.stdout or "{}")
    fmt = data.get("format") or {}
    tags = {}
    for group in [fmt.get("tags") or {}] + [s.get("tags") or {} for s in data.get("streams", [])]:
        for key, value in group.items():
            tags.setdefault(key.lower(), str(value).strip())
    return (
        tags.get("title", ""),
        tags.get("artist", ""),
        float(fmt.get("duration") or 0),
        tags.get("comment", ""),
    )


def tag_for_folder(name):
    """The tag of a folder (created, active, when it does not exist)."""
    for tag in MusicTag.objects.all():
        if music.normalize(tag.name) == music.normalize(name):
            return tag
    return MusicTag.objects.create(name=name[:60], target=0, order=500)


def scan_tag_folders():
    """New files in MUSIC_DIR/Etiquetas/<tag>/ join that tag. Returns how many."""
    root = music_dir() / TAG_FOLDER
    if not root.is_dir():
        return 0
    known = set(ImportedSong.objects.exclude(path="").values_list("path", flat=True))
    added = 0
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        tag = None
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in AUDIO_SUFFIXES:
                continue
            relative = path.relative_to(music_dir()).as_posix()
            if relative in known:
                continue
            try:
                title, artist, duration, note = _probe_tags(path)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                logger.warning("event=music_folder_unreadable path=%s error=%s", relative, exc)
                continue
            tag = tag or tag_for_folder(folder.name)
            now = timezone.now()
            song = ImportedSong.objects.create(
                source=ImportedSong.Source.FOLDER,
                title=(title or path.stem)[:255],
                artist=artist[:255],
                duration=duration,
                license_name=note[:40],
                path=relative,
                size=path.stat().st_size,
                status=Status.WAITING,
                waiting_since=now,
                next_try_at=now,
            )
            MusicTagAssignment.objects.create(song=song, tag=tag)
            known.add(relative)
            added += 1
    if added:
        request_scan()
    return added


# ---------------------------------------------------------------------------
# Linking with Navidrome and playlists (worker; web after a change, best effort)
# ---------------------------------------------------------------------------


def _same(a, b):
    return name_key(a or "") == name_key(b or "")


def find_in_navidrome(song, client):
    """Navidrome's id of a song: same title and artist, length within ±2 s."""
    path = music_dir() / song.path
    title, artist, duration = song.title, song.artist, song.duration
    if path.is_file():
        try:
            title, artist, duration, _note = _probe_tags(path)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    for found in client.search_songs(title or song.title, count=50):
        if (
            _same(found.title, title)
            and _same(found.artist, artist)
            and abs(found.duration - (duration or found.duration)) <= DURATION_TOLERANCE
        ):
            return found.id
    return None


def link_waiting(client=None, now=None):
    with translation.override(settings.LANGUAGE_CODE):
        return _link_waiting(client, now)


def _link_waiting(client=None, now=None):
    """Songs waiting for Navidrome's scan: look them up (every 15 minutes, for
    NAVIDROME_SCAN_WAIT_HOURS at most). Returns how many were linked."""
    client = client or Client.from_settings()
    if not client.configured:
        return 0
    now = now or timezone.now()
    waiting = ImportedSong.objects.filter(status=Status.WAITING).filter(
        Q(next_try_at__isnull=True) | Q(next_try_at__lte=now)
    )
    linked = 0
    for song in waiting:
        try:
            navidrome_id = find_in_navidrome(song, client)
        except SubsonicError as exc:
            logger.warning("event=music_link_unavailable error=%s", exc)
            return linked
        if navidrome_id:
            song.navidrome_id = navidrome_id
            song.status = Status.READY
            song.error = ""
            song.save(update_fields=["navidrome_id", "status", "error", "updated_at"])
            linked += 1
        elif now - (song.waiting_since or now) > timedelta(
            hours=settings.NAVIDROME_SCAN_WAIT_HOURS
        ):
            _fail(song, _("No apareció en Navidrome."))
        else:
            song.next_try_at = now + timedelta(minutes=settings.MUSIC_LINK_POLL_MINUTES)
            song.save(update_fields=["next_try_at", "updated_at"])
    return linked


def _playlist_ids(client):
    return {music.normalize(p.get("name")): str(p["id"]) for p in client.playlists() if p.get("id")}


def _ensure_playlist(client, name, known, stored_id=""):
    """Id of the playlist called `name`: the stored one (renamed if the tag was), one with
    that name, or a new public one."""
    key = music.normalize(name)
    if stored_id and stored_id in known.values():
        current = next(n for n, pid in known.items() if pid == stored_id)
        if current != key:
            client.update_playlist(stored_id, name=name)
            known.pop(current)
            known[key] = stored_id
        return stored_id
    if key in known:
        return known[key]
    playlist_id = client.create_playlist(name)
    client.update_playlist(playlist_id, public=True)
    known[key] = playlist_id
    return playlist_id


def _add(client, playlist_id, song_ids):
    for start in range(0, len(song_ids), PLAYLIST_CHUNK):
        client.update_playlist(playlist_id, add=song_ids[start : start + PLAYLIST_CHUNK])


def _remove(client, playlist_id, entries, song_ids):
    indexes = [index for index, entry in enumerate(entries) if entry in song_ids]
    if indexes:
        client.update_playlist(playlist_id, remove_indexes=indexes)


def sync_playlists(client=None):
    """Bring PhotoTag's playlists in line with its songs: add what is missing, take out
    deleted songs and tags removed in PhotoTag, and respect what was done by hand."""
    client = client or Client.from_settings()
    if not client.configured:
        return False
    try:
        _sync(client)
    except SubsonicError as exc:
        logger.warning("event=music_sync_failed error=%s", exc)
        return False
    finally:
        music.forget()
    return True


def _sync(client):
    known = _playlist_ids(client)
    now = timezone.now()
    gone = list(ImportedSong.objects.filter(status=Status.REJECTED).exclude(navidrome_id=""))
    gone_ids = {song.navidrome_id for song in gone}

    for tag in MusicTag.objects.all():
        rows = list(
            MusicTagAssignment.objects.filter(tag=tag)
            .exclude(song__navidrome_id="")
            .select_related("song")
        )
        if not tag.active and not tag.navidrome_playlist_id and not rows:
            continue
        playlist_id = _ensure_playlist(
            client, music.tag_playlist_name(tag.name), known, tag.navidrome_playlist_id
        )
        if playlist_id != tag.navidrome_playlist_id:
            tag.navidrome_playlist_id = playlist_id
            tag.save(update_fields=["navidrome_playlist_id"])
        entries = [song.id for song in client.playlist(playlist_id)]
        drop = {r.song.navidrome_id for r in rows if r.remove_pending} | gone_ids
        _remove(client, playlist_id, entries, drop)
        MusicTagAssignment.objects.filter(tag=tag, remove_pending=True).delete()
        present = set(entries) - drop
        to_add = []
        for row in rows:
            song = row.song
            if row.remove_pending or row.removed_by_hand or song.status != Status.READY:
                continue
            if song.navidrome_id in present:
                if row.added_at is None:
                    row.added_at = now
                    row.save(update_fields=["added_at"])
            elif row.added_at is not None:
                # PhotoTag put it there and somebody took it out: never again.
                row.removed_by_hand = True
                row.save(update_fields=["removed_by_hand"])
            else:
                to_add.append(row)
        _add(client, playlist_id, [row.song.navidrome_id for row in to_add])
        MusicTagAssignment.objects.filter(pk__in=[row.pk for row in to_add]).update(added_at=now)

    for name, flag, extra in (
        (settings.NAVIDROME_PLAYLIST, "in_general", {}),
        (settings.NAVIDROME_PLAYLIST_SHAREABLE, "in_shareable", {"shareable": True}),
    ):
        if not name:
            continue
        playlist_id = _ensure_playlist(client, name, known)
        entries = [song.id for song in client.playlist(playlist_id)]
        _remove(client, playlist_id, entries, gone_ids)
        ready = ImportedSong.objects.filter(status=Status.READY, **{flag: False}).exclude(
            navidrome_id=""
        )
        if extra.get("shareable"):
            ready = [song for song in ready if not song.is_nc]  # NC is not for sharing
        new = [song for song in ready if song.navidrome_id not in entries]
        _add(client, playlist_id, [song.navidrome_id for song in new])
        ImportedSong.objects.filter(pk__in=[song.pk for song in ready]).update(**{flag: True})
    ImportedSong.objects.filter(pk__in=[song.pk for song in gone]).update(
        navidrome_id="", in_general=False, in_shareable=False
    )


def delete_files():
    """Worker: delete the files of the songs an administrator deleted."""
    for song in ImportedSong.objects.filter(file_to_delete=True):
        if song.path:
            (music_dir() / song.path).unlink(missing_ok=True)
        song.file_to_delete = False
        song.save(update_fields=["file_to_delete", "updated_at"])


def run_link_job():
    """Worker job (every 15 minutes): link waiting songs, update playlists, delete files."""
    delete_files()
    link_waiting()
    sync_playlists()


def run_nightly():
    """Worker job (each night): the tag folders, then linking."""
    scan_tag_folders()
    run_link_job()


# ---------------------------------------------------------------------------
# Administration
# ---------------------------------------------------------------------------


def delete(user, song):
    """«Eliminar»: out of every PhotoTag playlist, file deleted (by the worker) and never
    imported again."""
    song.status = Status.REJECTED
    song.file_to_delete = bool(song.path)
    song.save(update_fields=["status", "file_to_delete", "updated_at"])
    song.assignments.update(remove_pending=True)
    audit.log(user, "music.song_delete", song, title=song.title, artist=song.artist)
    sync_playlists()


def set_tags(user, song, tags):
    """«Cambiar etiquetas»: a new tag adds the song to its playlist; a removed one takes it
    out."""
    wanted = {tag.pk for tag in tags}
    current = {row.tag_id: row for row in song.assignments.all()}
    for tag_id, row in current.items():
        if tag_id not in wanted and not row.remove_pending:
            if row.added_at is None:
                row.delete()
            else:
                row.remove_pending = True
                row.save(update_fields=["remove_pending"])
    for tag_id in wanted:
        row = current.get(tag_id)
        if row is None:
            MusicTagAssignment.objects.create(
                song=song, tag_id=tag_id, origin=MusicTagAssignment.Origin.MANUAL
            )
        elif row.remove_pending or row.removed_by_hand:
            row.remove_pending = row.removed_by_hand = False
            row.added_at = None
            row.origin = MusicTagAssignment.Origin.MANUAL
            row.save(update_fields=["remove_pending", "removed_by_hand", "added_at", "origin"])
    audit.log(user, "music.tag_edit", song, tags=sorted(wanted))
    sync_playlists()


def retry(song):
    """«Reintentar» a failed song: download it again or wait for Navidrome again."""
    now = timezone.now()
    if song.path:
        song.status = Status.WAITING
        song.waiting_since = song.next_try_at = now
    else:
        song.status = Status.DOWNLOADING
        if song.batch is None:
            song.batch = MusicImport.objects.create(status=MusicImport.Status.QUEUED)
        elif song.batch.status not in (
            MusicImport.Status.QUEUED,
            MusicImport.Status.RUNNING,
            MusicImport.Status.PAUSED,
        ):
            song.batch.status = MusicImport.Status.QUEUED
            song.batch.save(update_fields=["status"])
    song.error = ""
    song.save()
