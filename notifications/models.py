from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class PushSubscription(models.Model):
    """One browser/device subscribed to Web Push for a user."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions"
    )
    endpoint = models.URLField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    # Language active when subscribing: notifications are written in it.
    language = models.CharField(max_length=10, default="es")
    device_label = models.CharField(_("dispositivo"), max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_success_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} · {self.device_label or self.pk}"

    def as_subscription_info(self):
        return {"endpoint": self.endpoint, "keys": {"p256dh": self.p256dh, "auth": self.auth}}


class NotificationSettings(models.Model):
    """Which digests a user wants, and when each one was last sent."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_settings"
    )
    new_photos = models.BooleanField(_("Fotos nuevas para catalogar"), default=True)
    pending_votes = models.BooleanField(_("Propuestas pendientes de mi voto"), default=True)
    resolved = models.BooleanField(_("Mis propuestas aceptadas o rechazadas"), default=True)
    # Sent right away (no digest, no quiet hours): the user just asked for the scan.
    scans = models.BooleanField(_("Mis escaneos terminados"), default=True)
    # Immediate: a new level or badge (only collaborators earn them).
    achievements = models.BooleanField(_("Mis niveles y logros"), default=True)
    # docs/spec/celebrations.md: the full-screen celebration inside the app.
    celebrations = models.BooleanField(_("Celebrar en pantalla mis niveles y logros"), default=True)
    challenges = models.BooleanField(_("Retos para subir de nivel"), default=True)
    # Administrators only: new event types and places waiting for their review.
    reviews = models.BooleanField(_("Eventos y lugares nuevos para revisar"), default=True)
    # Questions for me and answers to my questions (spec 5.17).
    questions = models.BooleanField(_("Preguntas y respuestas"), default=True)
    # Stories told about the photos by someone else (docs/spec/voice-stories.md).
    stories = models.BooleanField(_("Historias nuevas"), default=True)
    # Birthdays of the day (docs/spec/life-dates.md); those who are gone, only if asked.
    birthdays = models.BooleanField(_("Cumpleaños"), default=True)
    birthdays_deceased = models.BooleanField(_("Cumpleaños de quienes ya no están"), default=False)
    birthdays_pets = models.BooleanField(_("Incluir mascotas en los cumpleaños"), default=False)
    # New videos: automatic ones and manual ones by others (rich-notifications.md).
    new_videos = models.BooleanField(_("Vídeos nuevos"), default=True)
    # Pictures in the notifications (a thumbnail, a face, a photo); they may show on the
    # lock screen (docs/spec/rich-notifications.md).
    images = models.BooleanField(_("Mostrar imágenes en los avisos"), default=True)
    # New anecdotes to guess (docs/spec/anecdotes.md): never who is in them.
    anecdotes = models.BooleanField(_("Anécdotas nuevas"), default=True)
    # One notification per release with what's new (docs/spec/whats-new.md), collaborators.
    whats_new = models.BooleanField(_("Novedades de PhotoTag"), default=True)
    # Start "now" so a new user is not notified about the whole history.
    new_photos_sent_at = models.DateTimeField(default=timezone.now)
    pending_votes_sent_at = models.DateTimeField(default=timezone.now)
    resolved_sent_at = models.DateTimeField(default=timezone.now)
    challenge_sent_at = models.DateTimeField(default=timezone.now)
    reviews_sent_at = models.DateTimeField(default=timezone.now)
    questions_sent_at = models.DateTimeField(default=timezone.now)
    answers_sent_at = models.DateTimeField(default=timezone.now)
    stories_sent_at = models.DateTimeField(default=timezone.now)
    anecdotes_sent_at = models.DateTimeField(default=timezone.now)
    new_videos_sent_at = models.DateTimeField(default=timezone.now)
    birthdays_sent_on = models.DateField(null=True, blank=True)  # once a day

    def __str__(self):
        return str(self.user)

    @classmethod
    def for_user(cls, user):
        obj, _ = cls.objects.get_or_create(user=user)
        return obj


class WhatsNewState(models.Model):
    """Singleton: the highest «seq» of phototag/whats_new.json already announced by push
    (docs/spec/whats-new.md), so a release is never announced twice."""

    announced_seq = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"announced up to {self.announced_seq}"

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]
