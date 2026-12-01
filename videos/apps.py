from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class VideosConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "videos"
    verbose_name = _("Vídeos")

    def ready(self):
        # Sources and styles register themselves in the engine when imported.
        from videos import signals  # noqa: F401
        from videos.services.sources import event, person, theme  # noqa: F401
        from videos.services.styles import ken_burns, years  # noqa: F401
