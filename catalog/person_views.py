"""Person sheet actions: honorific, nicknames and relationships (spec 5.12 and 5.13).

Saved directly, without a vote. Plain POST forms that go back to the person sheet
(boosted with HTMX in the page, so only the main content is swapped); errors are shown
as messages.
"""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog.models import Person, PersonNickname, Relationship
from catalog.services import person_details, relationships


def data_sheet_url(person_id, section):
    """The person page with «Editar datos» open on `section` (person-page-redesign.md, 2)."""
    return f"{reverse('person_detail', args=[person_id])}?sheet=data&section={section}"


def _back(request, person_id, sheet="", section=""):
    """Back to the person page, opening again the sheet the form came from (and its
    block). A form of the «Familia» tab (from_tab) goes back to the tab, with no sheet."""
    url = request.POST.get("next")
    if not url or not url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        url = reverse("person_detail", args=[person_id])
    if request.POST.get("from_tab"):
        sheet = ""
    query = f"sheet={sheet}" + (f"&section={section}" if section else "")
    return redirect(f"{url}?{query}" if sheet else url)


def _run(request, person_id, sheet, action, success=None, section=""):
    try:
        action()
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        if success:
            messages.success(request, success)
    return _back(request, person_id, sheet, section)


@require_POST
def set_honorific(request, pk):
    person = get_object_or_404(Person, pk=pk)
    return _run(
        request,
        person.pk,
        "data",
        lambda: person_details.set_honorific(
            request.user, person, request.POST.get("honorific", "")
        ),
        section="person-data-name",
    )


@require_POST
def set_pet(request, pk):
    """«Es una mascota» / «Es una persona» from «Editar datos» (spec 5.16)."""
    person = get_object_or_404(Person, pk=pk)
    is_pet = request.POST.get("is_pet") == "1"
    return _run(
        request,
        person.pk,
        "data",
        lambda: person_details.set_pet(request.user, person, is_pet),
        _("Marcada como mascota.") if is_pet else _("Marcada como persona."),
        section="person-data-pet",
    )


@require_POST
def set_sex(request, pk):
    """«Sexo» segmented control of «Editar datos» (family-tree.md)."""
    person = get_object_or_404(Person, pk=pk)
    return _run(
        request,
        person.pk,
        "data",
        lambda: person_details.set_sex(request.user, person, request.POST.get("sex", "")),
        section="person-data-sex",
    )


@require_POST
def add_nickname(request, pk):
    person = get_object_or_404(Person, pk=pk)
    return _run(
        request,
        person.pk,
        "data",
        lambda: person_details.add_nickname(
            request.user, person, request.POST.get("nickname", ""), request.POST.get("emoji", "")
        ),
        section="person-data-nicknames",
    )


@require_POST
def set_nickname_emoji(request, pk):
    nickname = get_object_or_404(PersonNickname, pk=pk)
    return _run(
        request,
        nickname.person_id,
        "data",
        lambda: person_details.set_nickname_emoji(
            request.user, nickname, request.POST.get("emoji", "")
        ),
        section="person-data-nicknames",
    )


@require_POST
def remove_nickname(request, pk):
    nickname = get_object_or_404(PersonNickname, pk=pk)
    return _run(
        request,
        nickname.person_id,
        "data",
        lambda: person_details.remove_nickname(request.user, nickname),
        section="person-data-nicknames",
    )


@require_POST
def add_relationship(request, pk):
    person = get_object_or_404(Person, pk=pk)

    def action():
        other_id = request.POST.get("person_id", "")
        other = (
            get_object_or_404(Person.objects.active(), pk=other_id) if other_id.isdigit() else None
        )
        relationship = relationships.add(
            request.user,
            person,
            request.POST.get("role", ""),
            other=other,
            other_name=request.POST.get("name", ""),
            new_person=request.POST.get("new_person") == "1",
            activity=request.POST.get("activity", ""),
        )
        # A parent under 12 when the child was born: warned, never blocked (life-dates.md).
        if relationship.kind == Relationship.Kind.PARENT:
            from catalog.services import life_dates

            warning = life_dates.parent_too_young(relationship.person_from, relationship.person_to)
            if warning:
                messages.warning(request, warning)

    return _run(request, person.pk, "family", action, _("Relación guardada."))


@require_POST
def remove_relationship(request, pk):
    relationship = get_object_or_404(Relationship, pk=pk)
    return _run(
        request,
        relationship.person_from_id,
        "family",
        lambda: relationships.remove(request.user, relationship),
    )


@require_POST
def person_veto(request, pk):
    """«Vetar»: the person disappears for this user only (docs/spec/vetoes.md)."""
    from catalog.services import vetoes

    person = get_object_or_404(Person, pk=pk).resolved()
    try:
        vetoes.veto(request.user, person)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("person_detail", pk=person.pk)
    messages.success(
        request,
        _("Ya no verás a esta persona. Puedes quitar el veto en Mi perfil."),
    )
    return redirect("persons")


@require_POST
def person_unveto(request, pk):
    """«Quitar veto» from Mi perfil."""
    from catalog.services import vetoes

    person = get_object_or_404(Person, pk=pk)
    if vetoes.lift(request.user, person):
        messages.success(request, _("Veto quitado: vuelves a ver a %(name)s.") % {"name": person})
    return redirect(f"{reverse('profile')}#setting-vetoes")


@require_POST
def face_candidate_skip(request, pk, face_pk):
    """«No es <persona>» on a candidate of «Puede que aparezca en»: that face is never
    offered for that person again, to anyone (fix-face-candidates-quality.md, 6). With
    HTMX the card goes at once (an empty answer swaps it out)."""
    from django.http import HttpResponse

    from accounts.services import audit
    from catalog.models import Face, FaceCandidateSkip

    person = get_object_or_404(Person, pk=pk)
    face = get_object_or_404(Face, pk=face_pk, person__isnull=True)
    _skip, created = FaceCandidateSkip.objects.get_or_create(
        person=person, face=face, defaults={"user": request.user}
    )
    if created:
        audit.log(request.user, "face.candidate_skip", person, face=face.pk)
    if request.htmx_partial:
        return HttpResponse("")
    return redirect("person_detail", pk=person.pk)


@admin_required
@require_POST
def face_candidate_unskip(request, pk, face_pk):
    """«Deshacer» in «Caras descartadas como <persona>» (administrators)."""
    from accounts.services import audit
    from catalog.models import FaceCandidateSkip

    person = get_object_or_404(Person, pk=pk)
    deleted, _rows = FaceCandidateSkip.objects.filter(person=person, face_id=face_pk).delete()
    if deleted:
        audit.log(request.user, "face.candidate_unskip", person, face=face_pk)
    return redirect(reverse("person_detail", args=[person.pk]) + "#person-more-title")
