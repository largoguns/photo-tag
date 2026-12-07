from django import forms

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
            "challenges",
            "reviews",
            "questions",
            "stories",
            "anecdotes",
            "birthdays",
            "birthdays_deceased",
            "birthdays_pets",
            "whats_new",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # What's new is announced to collaborators only (docs/spec/whats-new.md).
        user = getattr(self.instance, "user", None)
        if user is None or not user.is_player:
            self.fields.pop("whats_new")
