"""Memory videos (docs/spec/videos.md): a VideoJob is both the background task and its video."""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _


class VideoJob(models.Model):
    class SourceType(models.TextChoices):
        PERSON = "person", _("Persona")
        EVENT = "event", _("Evento")
        EVENT_TYPE = "event_type", _("Temática")
        PERSON_EVENT_TYPE = "person_event_type", _("Persona y temática")
        PERSON_PHOTOS = "person_photos", _("Todas las fotos de una persona")

    class Style(models.TextChoices):
        YEARS = "years", _("Paso de los años")
        MORPH = "morph", _("Morphing")
        KEN_BURNS = "ken_burns", _("Ken Burns")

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

    # What to render: style, options (section 8.1) and the selected items with chapters.
    style = models.CharField(_("estilo"), max_length=20, choices=Style.choices)
    options = models.JSONField(default=dict, blank=True)
    items = models.JSONField(default=list, blank=True)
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
    # The source changed since the video was made (docs/spec/videos.md, 9.3).
    stale = models.BooleanField(default=False)
    # An automatic video that replaces an outdated one: deleted when this one is done.
    replaces = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "origin", "created_at"])]

    def __str__(self):
        return gettext("Vídeo %(id)s (%(status)s)") % {
            "id": self.pk,
            "status": self.get_status_display(),
        }

    @property
    def is_active(self):
        return self.status in self.ACTIVE_STATUSES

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
    # When the nightly task last marked outdated videos (once per night).
    freshness_checked_at = models.DateTimeField(null=True, blank=True)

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
