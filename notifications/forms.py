from django import forms
from django.utils.translation import gettext_lazy as _

from notifications.models import NotificationSettings


class NotificationSettingsForm(forms.ModelForm):
    class Meta:
        model = NotificationSettings
        fields = [
            "new_photos",
            "pending_votes",
            "resolved",
            "scans",
            "achievements",
            "celebrations",
            "challenges",
            "reviews",
            "questions",
            "stories",
            "anecdotes",
            "new_videos",
            "birthdays",
            "birthdays_deceased",
            "birthdays_pets",
            "whats_new",
            "images",
        ]
        help_texts = {
            "images": _(
                "Las imágenes pueden verse en la pantalla de bloqueo. En Android puedes ocultar "
                "el contenido de los avisos con el móvil bloqueado desde los ajustes del sistema."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # What's new is announced to collaborators only (docs/spec/whats-new.md).
        user = getattr(self.instance, "user", None)
        if user is None or not user.is_player:
            self.fields.pop("whats_new")
            # Only collaborators score: no celebrations (docs/spec/celebrations.md).
            self.fields.pop("celebrations")
