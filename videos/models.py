"""Memory videos (docs/spec/videos.md): a VideoJob is both the background task and its video."""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import get_language, gettext
from django.utils.translation import gettext_lazy as _


class VideoJob(models.Model):
    class SourceType(models.TextChoices):
        PERSON = "person", _("Persona")
        EVENT = "event", _("Evento")
        EVENT_TYPE = "event_type", _("Temática")
        PERSON_EVENT_TYPE = "person_event_type", _("Persona y temática")
        PERSON_PHOTOS = "person_photos", _("Todas las fotos de una persona")
        ANECDOTE = "anecdote", _("Anécdota")

    class Style(models.TextChoices):
        YEARS = "years", _("Paso de los años")
        MORPH = "morph", _("Morphing")
        # Named by what it looks like: users do not know who Ken Burns is.
        KEN_BURNS = "ken_burns", _("Zoom y desplazamiento")
        ANECDOTE = "anecdote", _("Adivinanza")

    class Origin(models.TextChoices):
        MANUAL = "manual", _("Manual")
        AUTO = "auto", _("Automático")

    class Status(models.TextChoices):
        QUEUED = "queued", _("En cola")
        RUNNING = "running", _("Generándose")
        DONE = "done", _("Listo")
        FAILED = "failed", _("Error")
        CANCELLED = "cancelled", _("Cancelado")

    ACTIVE_STATUSES = (Status.QUEUED, Status.RUNNING)

    # Source. An event is the accepted event type + free description of its photos
    # (there is no Event entity; see docs/spec/videos.md, section 18).
    source_type = models.CharField(_("fuente"), max_length=20, choices=SourceType.choices)
    person = models.ForeignKey(
        "catalog.Person", null=True, blank=True, on_delete=models.CASCADE, related_name="videos"
    )
    event_type = models.ForeignKey(
        "catalog.EventType", null=True, blank=True, on_delete=models.CASCADE, related_name="videos"
    )
    event_description = models.CharField(max_length=255, blank=True)
    # A narrated anecdote's riddle video (docs/spec/anecdote-videos.md).
    anecdote = models.ForeignKey(
        "catalog.Anecdote",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="video_jobs",
    )

    # What to render: style, options (section 8.1) and the selected items with chapters.
    style = models.CharField(_("estilo"), max_length=20, choices=Style.choices)
    options = models.JSONField(default=dict, blank=True)
    items = models.JSONField(default=list, blank=True)
    # Photos in their best version, colour or restored (docs/spec/display.md); off, the
    # originals.
    versions = models.BooleanField(_("Usar versiones mejoradas"), default=True)
    title = models.CharField(_("título"), max_length=255)
    year_from = models.PositiveSmallIntegerField(null=True, blank=True)
    year_to = models.PositiveSmallIntegerField(null=True, blank=True)
    source_fingerprint = models.CharField(max_length=64, blank=True)

    origin = models.CharField(
        _("origen"), max_length=10, choices=Origin.choices, default=Origin.MANUAL
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="video_jobs",
    )

    status = models.CharField(
        _("estado"), max_length=10, choices=Status.choices, default=Status.QUEUED
    )
    progress = models.PositiveSmallIntegerField(default=0)
    cancel_requested = models.BooleanField(default=False)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    # Result, in the videos storage (videos/services/storage.py).
    duration_seconds = models.FloatField(null=True, blank=True)
    video_key = models.CharField(max_length=255, blank=True)
    video_size = models.PositiveBigIntegerField(default=0)
    thumbnail_key = models.CharField(max_length=255, blank=True)
    # Song used (id, title, artist, licence) or null; and a notice about the result, e.g.
    # «Navidrome did not answer: the video has no music» (docs/spec/videos.md, 10.5).
    music = models.JSONField(null=True, blank=True)
    notice = models.CharField(max_length=255, blank=True)
    # Last error downloading the song when the video has none (10.5): «download:
    # TimeoutError», «download: HTTP 404», «ffprobe: …». Shown in the video admin.
    music_error = models.CharField(max_length=255, blank=True, default="")
    # The source changed since the video was made (docs/spec/videos.md, 9.3).
    stale = models.BooleanField(default=False)
    # An automatic video that replaces an outdated one: deleted when this one is done.
    replaces = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "origin", "created_at"])]
        constraints = [
            # One anecdote, one job on its way at most (anecdote-videos.md, 4).
            models.UniqueConstraint(
                fields=["anecdote"],
                condition=models.Q(status__in=["queued", "running"]),
                name="one_active_job_per_anecdote",
            )
        ]

    def __str__(self):
        return gettext("Vídeo %(id)s (%(status)s)") % {
            "id": self.pk,
            "status": self.get_status_display(),
        }

    @property
    def is_active(self):
        return self.status in self.ACTIVE_STATUSES

    @staticmethod
    def _version(key):
        import hashlib

        return hashlib.sha1(key.encode()).hexdigest()[:12] if key else ""

    @property
    def video_version(self):
        """``?v=`` of the video file: a new file always has a new key (catalog/http.py)."""
        return self._version(self.video_key)

    @property
    def thumbnail_version(self):
        return self._version(self.thumbnail_key)

    @property
    def canvas(self):
        from videos.services.canvas import SQUARE, for_format

        return for_format((self.options or {}).get("format", SQUARE))

    @property
    def is_vertical(self):
        return self.canvas.height > self.canvas.width

    @property
    def thumbnail_height(self):
        """Height of the 640 px wide thumbnail (for the <img> size attributes)."""
        return round(640 * self.canvas.height / self.canvas.width)


class VideoView(models.Model):
    """A play (or download) of a video by a user: «nuevo» marks and the space limit (11)."""

    video = models.ForeignKey(VideoJob, on_delete=models.CASCADE, related_name="views")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="video_views"
    )
    viewed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-viewed_at"]
        indexes = [models.Index(fields=["video", "user", "viewed_at"])]

    def __str__(self):
        return f"{self.user} → {self.video_id} ({self.viewed_at:%Y-%m-%d %H:%M})"


class VideoSettings(models.Model):
    """Singleton: which sources get automatic videos (docs/spec/videos.md, 9.2)."""

    auto_person = models.BooleanField(_("vídeos automáticos de personas"), default=True)
    auto_event = models.BooleanField(_("vídeos automáticos de eventos"), default=True)
    auto_event_type = models.BooleanField(_("vídeos automáticos de temáticas"), default=True)
    # Birthday videos, made the night before (docs/spec/life-dates.md).
    auto_birthday = models.BooleanField(_("vídeos de cumpleaños"), default=True)
    # Whose turn it is tonight (docs/spec/videos.md, 9): an index of auto.ROTATION, moved
    # on only when the night's video of that kind is queued.
    auto_rotation = models.PositiveSmallIntegerField(default=0)
    # When the nightly task last marked outdated videos (once per night).
    freshness_checked_at = models.DateTimeField(null=True, blank=True)
    # When PhotoTag last changed its Navidrome playlists (music-tags.md). Part of the cache
    # key of the music library, so the web sees at once what the worker changed (each
    # process has its own cache).
    music_changed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = _("ajustes de vídeos")

    def __str__(self):
        return gettext("Ajustes de vídeos")

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]

    def enabled_for(self, source_type):
        return {
            VideoJob.SourceType.PERSON: self.auto_person,
            VideoJob.SourceType.EVENT: self.auto_event,
            VideoJob.SourceType.EVENT_TYPE: self.auto_event_type,
        }.get(source_type, False)


# ---------------------------------------------------------------------------
# Tagged music (docs/spec/music-tags.md)
# ---------------------------------------------------------------------------


class MusicTag(models.Model):
    """A music tag: its Navidrome playlist is «<NAVIDROME_PLAYLIST> – <name>». The Jamendo
    importer fills it from `jamendo_tags` (and `jamendo_search`)."""

    name = models.CharField(_("nombre"), max_length=60, unique=True)
    name_en = models.CharField(_("nombre en inglés"), max_length=60, blank=True)
    jamendo_tags = models.JSONField(_("etiquetas de Jamendo"), default=list, blank=True)
    jamendo_search = models.CharField(_("búsqueda en Jamendo"), max_length=100, blank=True)
    instrumental_only = models.BooleanField(_("solo instrumentales"), default=False)
    target = models.PositiveSmallIntegerField(_("canciones objetivo"), default=40)
    order = models.PositiveSmallIntegerField(_("orden"), default=0)
    active = models.BooleanField(_("activa"), default=True)
    # Where «Buscar más» goes on: {query key: next offset}.
    jamendo_offsets = models.JSONField(default=dict, blank=True, editable=False)
    navidrome_playlist_id = models.CharField(max_length=64, blank=True, editable=False)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        if self.name_en and (get_language() or "").startswith("en"):
            return self.name_en
        return self.name


class EventTypeMusicTag(models.Model):
    """The music tags of an event type, by preference (Navidad → Navidad; Feria →
    Sevillanas, Festivo)."""

    event_type = models.ForeignKey(
        "catalog.EventType", on_delete=models.CASCADE, related_name="music_links"
    )
    tag = models.ForeignKey(MusicTag, on_delete=models.CASCADE, related_name="event_links")
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["event_type", "position", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["event_type", "tag"], name="unique_event_music_tag")
        ]

    def __str__(self):
        return f"{self.event_type_id} → {self.tag}"


class MusicImport(models.Model):
    """A batch of songs chosen in the preview and downloaded by the worker."""

    class Status(models.TextChoices):
        PREVIEW = "preview", _("Vista previa")
        QUEUED = "queued", _("En cola")
        RUNNING = "running", _("Descargando")
        PAUSED = "paused", _("En pausa")
        DONE = "done", _("Terminada")
        CANCELLED = "cancelled", _("Descartada")

    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PREVIEW, db_index=True
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    message = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.get_status_display()} {self.pk}"

    @property
    def active(self):
        return self.status in (self.Status.QUEUED, self.Status.RUNNING, self.Status.PAUSED)


class ImportedSong(models.Model):
    """A song PhotoTag put in the music folder: from Jamendo or from a tag folder."""

    class Source(models.TextChoices):
        JAMENDO = "jamendo", "Jamendo"
        FOLDER = "folder", _("Carpeta de etiqueta")

    class Status(models.TextChoices):
        CANDIDATE = "candidate", _("Candidata")
        DOWNLOADING = "downloading", _("Por descargar")
        WAITING = "waiting_navidrome", _("Esperando a Navidrome")
        READY = "ready", _("Lista")
        FAILED = "failed", _("Con error")
        REJECTED = "rejected", _("Eliminada")

    source = models.CharField(max_length=10, choices=Source.choices, default=Source.JAMENDO)
    jamendo_id = models.CharField(max_length=32, null=True, blank=True, unique=True)
    navidrome_id = models.CharField(max_length=64, blank=True, db_index=True)
    batch = models.ForeignKey(
        MusicImport, null=True, blank=True, on_delete=models.SET_NULL, related_name="songs"
    )
    title = models.CharField(max_length=255, blank=True)
    artist = models.CharField(max_length=255, blank=True)
    album = models.CharField(max_length=255, blank=True)
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    duration = models.FloatField(default=0)
    license_url = models.URLField(max_length=255, blank=True)
    license_name = models.CharField(max_length=40, blank=True)  # «CC BY-SA 4.0»
    source_tags = models.JSONField(default=list, blank=True)  # Jamendo's, lower case
    download_url = models.URLField(max_length=500, blank=True)
    audio_url = models.URLField(max_length=500, blank=True)  # Jamendo's stream (preview)
    page_url = models.URLField(max_length=500, blank=True)  # the song on Jamendo
    estimated_bytes = models.PositiveBigIntegerField(default=0)
    path = models.CharField(max_length=500, blank=True)  # relative to MUSIC_DIR
    size = models.PositiveBigIntegerField(default=0)
    tags = models.ManyToManyField(
        MusicTag, through="MusicTagAssignment", related_name="songs", blank=True
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.CANDIDATE, db_index=True
    )
    error = models.TextField(blank=True)
    file_to_delete = models.BooleanField(default=False)  # «Eliminar»: the worker deletes it
    in_general = models.BooleanField(default=False)  # added to the general playlist
    in_shareable = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    waiting_since = models.DateTimeField(null=True, blank=True)
    next_try_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["artist", "title", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["path"], condition=~models.Q(path=""), name="unique_music_path"
            )
        ]

    def __str__(self):
        return f"{self.artist} — {self.title}" if self.artist else self.title

    @property
    def is_nc(self):
        return "-nc" in self.license_url.lower() or "by-nc" in self.license_name.lower()


class MusicTagAssignment(models.Model):
    """A song in a tag (its playlist). PhotoTag only adds to playlists on its own: a song it
    added that is no longer there was removed by hand and is never added again."""

    class Origin(models.TextChoices):
        AUTO = "auto", _("Automática")
        MANUAL = "manual", _("A mano")

    song = models.ForeignKey(ImportedSong, on_delete=models.CASCADE, related_name="assignments")
    tag = models.ForeignKey(MusicTag, on_delete=models.CASCADE, related_name="assignments")
    origin = models.CharField(max_length=10, choices=Origin.choices, default=Origin.AUTO)
    created_at = models.DateTimeField(default=timezone.now)
    added_at = models.DateTimeField(null=True, blank=True)  # put in the playlist
    removed_by_hand = models.BooleanField(default=False)
    remove_pending = models.BooleanField(default=False)  # «Cambiar etiquetas»: take it out

    class Meta:
        ordering = ["tag__order", "tag__name"]
        constraints = [
            models.UniqueConstraint(fields=["song", "tag"], name="unique_song_music_tag")
        ]

    def __str__(self):
        return f"{self.song} → {self.tag}"
