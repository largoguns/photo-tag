from django import forms
from django.utils.translation import gettext_lazy as _

from catalog.models import CatalogSettings, EventType, Person


class EventTypeForm(forms.ModelForm):
    # Music of its videos (docs/spec/music-tags.md): tags by preference.
    music_tags = forms.CharField(
        label=_("Etiquetas de música"),
        required=False,
        max_length=300,
    )

    class Meta:
        model = EventType
        fields = [
            "name",
            "name_en",
            "subjects",
            "order",
            "active",
            "auto_theme_videos",
            "is_catch_all",
        ]

    def __init__(self, *args, **kwargs):
        from videos.models import MusicTag

        super().__init__(*args, **kwargs)
        names = ", ".join(MusicTag.objects.filter(active=True).values_list("name", flat=True))
        self.fields["music_tags"].help_text = _(
            "Por orden de preferencia, separadas por comas. La música automática de sus "
            "vídeos sale de las canciones con todas ellas (o con la primera). Disponibles: "
            "%(names)s."
        ) % {"names": names or "—"}
        if self.instance.pk:
            self.initial["music_tags"] = ", ".join(
                link.tag.name for link in self.instance.music_links.select_related("tag")
            )

    def clean_music_tags(self):
        from videos.models import MusicTag
        from videos.services.music import normalize

        catalogue = {normalize(tag.name): tag for tag in MusicTag.objects.all()}
        tags, unknown = [], []
        for name in self.cleaned_data["music_tags"].split(","):
            if not name.strip():
                continue
            tag = catalogue.get(normalize(name))
            if tag is None:
                unknown.append(name.strip())
            elif tag not in tags:
                tags.append(tag)
        if unknown:
            raise forms.ValidationError(
                _("No existen estas etiquetas de música: %(names)s.")
                % {"names": ", ".join(unknown)}
            )
        return tags

    def save(self, commit=True):
        from videos.models import EventTypeMusicTag

        event_type = super().save(commit)
        if commit:
            EventTypeMusicTag.objects.filter(event_type=event_type).delete()
            EventTypeMusicTag.objects.bulk_create(
                EventTypeMusicTag(event_type=event_type, tag=tag, position=index)
                for index, tag in enumerate(self.cleaned_data.get("music_tags") or [])
            )
        return event_type


class ThresholdsForm(forms.ModelForm):
    class Meta:
        model = CatalogSettings
        fields = ["vote_min_approvals", "vote_approval_ratio"]
        help_texts = {
            "vote_min_approvals": (
                _("Votos a favor necesarios para aceptar (o en contra para rechazar).")
            ),
            "vote_approval_ratio": _("Proporción mínima de votos a favor, entre 0 y 1."),
        }

    def clean_vote_min_approvals(self):
        value = self.cleaned_data["vote_min_approvals"]
        if value < 1:
            raise forms.ValidationError(_("Debe ser al menos 1."))
        return value

    def clean_vote_approval_ratio(self):
        value = self.cleaned_data["vote_approval_ratio"]
        if not 0 < value <= 1:
            raise forms.ValidationError(_("Debe estar entre 0 y 1."))
        return value


class MergePersonsForm(forms.Form):
    source = forms.ModelChoiceField(
        label=_("Persona a fusionar (desaparece)"), queryset=Person.objects.none()
    )
    target = forms.ModelChoiceField(
        label=_("Fusionar en (se conserva)"), queryset=Person.objects.none()
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        people = Person.objects.active().order_by("display_name")
        self.fields["source"].queryset = people
        self.fields["target"].queryset = people

    def clean(self):
        data = super().clean()
        if data.get("source") and data.get("source") == data.get("target"):
            raise forms.ValidationError(_("Elige dos personas distintas."))
        return data
