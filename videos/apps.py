from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class VideosConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "videos"
    verbose_name = _("Vídeos")

    def ready(self):
        from videos import signals  # noqa: F401
        from videos.services.sources import person  # noqa: F401  (registers the source)
        from videos.services.styles import years  # noqa: F401  (registers the style)
