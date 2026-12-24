from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from videos.models import VideoJob
from videos.services import canvas, color

YEAR_MIN, YEAR_MAX = 1850, 2100


class MusicFields(forms.Form):
    """«Música» and «Ajustar a la música» (docs/spec/videos.md, 8.1 and 10.2)."""

    music = forms.CharField(label=_("Música"), required=False, initial="none")
    fit_to_music = forms.BooleanField(label=_("Ajustar a la música"), required=False, initial=True)

    def clean_music(self):
        from videos.services import music

        value = (self.cleaned_data.get("music") or "none").strip()
        if value == "none":
            return value
        library = music.library()
        if not library.available:
            raise ValidationError(_("La música no está disponible ahora. Elige «Sin música»."))
        if value != "auto" and library.find(value) is None:
            raise ValidationError(_("Esa canción ya no está en las playlists de PhotoTag."))
        return value


class VersionFields(forms.Form):
    """Which version of the photos the video shows (docs/spec/display.md)."""

    versions = forms.BooleanField(label=_("Usar versiones mejoradas"), required=False, initial=True)


class PersonVideoForm(MusicFields, VersionFields):
    """Options of a person video (docs/spec/videos.md, 8.1); only those already available."""

    style = forms.ChoiceField(
        label=_("Estilo"),
        choices=[(VideoJob.Style.YEARS, VideoJob.Style.YEARS.label)],
        initial=VideoJob.Style.YEARS,
    )
    year_from = forms.IntegerField(
        label=_("Desde"), required=False, min_value=YEAR_MIN, max_value=YEAR_MAX
    )
    year_to = forms.IntegerField(
        label=_("Hasta"), required=False, min_value=YEAR_MIN, max_value=YEAR_MAX
    )
    include_decade_dates = forms.BooleanField(
        label=_("Incluir fotos con fecha por década"), required=False
    )
    format = forms.ChoiceField(
        label=_("Formato"),
        choices=[
            (canvas.SQUARE, _("Cuadrado")),
            (canvas.LANDSCAPE, _("Horizontal")),
            (canvas.VERTICAL, _("Vertical (móvil)")),
        ],
        initial=canvas.SQUARE,
        widget=forms.RadioSelect,
    )
    color = forms.ChoiceField(
        label=_("Color"),
        choices=[
            (color.NATURAL, _("Natural")),
            (color.BW, _("Blanco y negro")),
            (color.SEPIA, _("Sepia")),
        ],
        initial=color.NATURAL,
        widget=forms.RadioSelect,
    )
    highlight_face = forms.BooleanField(label=_("Destacar la cara"), required=False, initial=True)
    smooth_motion = forms.BooleanField(label=_("Movimiento suave"), required=False, initial=True)
    morph = forms.BooleanField(label=_("Transición con morphing"), required=False, initial=False)
    show_event = forms.BooleanField(
        label=_("Mostrar el evento junto al año"), required=False, initial=False
    )
    # The age instead of the year, when the birth date is known (life-dates.md).
    show_age = forms.BooleanField(label=_("Mostrar la edad"), required=False, initial=True)

    def clean(self):
        data = super().clean()
        start, end = data.get("year_from"), data.get("year_to")
        if start and end and start > end:
            raise ValidationError(_("El año «desde» no puede ser posterior a «hasta»."))
        return data

    def selection_options(self):
        """Options that change which faces are used (for the live preview)."""
        data = {}
        if self.is_bound:
            self.is_valid()
            data = self.cleaned_data  # the valid fields, even if others are not
        return {
            "year_from": data.get("year_from"),
            "year_to": data.get("year_to"),
            "include_decade_dates": data.get("include_decade_dates", False),
            "format": data.get("format") or canvas.SQUARE,
        }


class EventVideoForm(MusicFields, VersionFields):
    """Options of an event video (docs/spec/videos.md, 8.1); only those already available."""

    style = forms.ChoiceField(
        label=_("Estilo"),
        choices=[(VideoJob.Style.KEN_BURNS, VideoJob.Style.KEN_BURNS.label)],
        initial=VideoJob.Style.KEN_BURNS,
    )
    format = forms.ChoiceField(
        label=_("Formato"),
        choices=[
            (canvas.LANDSCAPE, _("Horizontal")),
            (canvas.SQUARE, _("Cuadrado")),
            (canvas.VERTICAL, _("Vertical (móvil)")),
        ],
        initial=canvas.LANDSCAPE,
        widget=forms.RadioSelect,
    )
    color = forms.ChoiceField(
        label=_("Color"),
        choices=[
            (color.NATURAL, _("Natural")),
            (color.BW, _("Blanco y negro")),
            (color.SEPIA, _("Sepia")),
        ],
        initial=color.NATURAL,
        widget=forms.RadioSelect,
    )
    show_year = forms.BooleanField(label=_("Mostrar el año en cada foto"), required=False)


def parse_photo_picks(data):
    """Set of photo pks ticked in the preview, or None if the preview was not sent."""
    if "photos-sent" not in data:
        return None
    return {int(value) for value in data.getlist("photo") if value.isdigit()}


def parse_picks(data, selection):
    """{year: face pk or None} from the preview radios («year-1985» = pk or "")."""
    picks = {}
    for choice in selection.years:
        value = data.get(f"year-{choice.year}")
        if value is None:
            continue
        picks[choice.year] = int(value) if value.isdigit() else None
    return picks
