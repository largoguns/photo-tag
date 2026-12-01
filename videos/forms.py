from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from videos.models import VideoJob
from videos.services import canvas, color

YEAR_MIN, YEAR_MAX = 1850, 2100


class PersonVideoForm(forms.Form):
    """Options of a person video (docs/videos.md, 8.1); only those already available."""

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
        choices=[(canvas.SQUARE, _("Cuadrado")), (canvas.LANDSCAPE, _("Horizontal"))],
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
    show_event = forms.BooleanField(
        label=_("Mostrar el evento junto al año"), required=False, initial=False
    )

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


class EventVideoForm(forms.Form):
    """Options of an event video (docs/videos.md, 8.1); only those already available."""

    style = forms.ChoiceField(
        label=_("Estilo"),
        choices=[(VideoJob.Style.KEN_BURNS, VideoJob.Style.KEN_BURNS.label)],
        initial=VideoJob.Style.KEN_BURNS,
    )
    format = forms.ChoiceField(
        label=_("Formato"),
        choices=[(canvas.LANDSCAPE, _("Horizontal")), (canvas.SQUARE, _("Cuadrado"))],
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
