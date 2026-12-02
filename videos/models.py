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
