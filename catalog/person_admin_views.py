"""Delete people, the bin and «Limpiar personas» (docs/spec/delete-persons.md).
Administrators only."""

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog.models import DeletedPerson, Face, Person
from catalog.services import avatars, person_deletion, person_details


def _ids(values):
    return sorted({int(value) for value in values if str(value).isdigit()})


@admin_required
def person_delete(request, pk):
    """GET: the body of the «Eliminar a…» sheet. POST: delete."""
    person = get_object_or_404(Person.objects.active(), pk=pk)
    if request.method == "POST":
        try:
            person_deletion.delete(
                request.user, person, ignore_faces=request.POST.get("ignore_faces") == "1"
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("person_detail", pk=person.pk)
        messages.success(
            request,
            _(
                "Se ha eliminado a %(name)s. Puedes recuperarla durante %(days)d días "
                "desde la papelera."
            )
            % {"name": person.shown_name, "days": settings.DELETED_PERSON_KEEP_DAYS},
        )
        return redirect(
            "admin_people_cleanup" if request.POST.get("next") == "cleanup" else "persons"
        )
    summary = person_deletion.impact(person)
    return render(
        request,
        "catalog/_person_delete.html",
        {
            "person": person,
            "impact": summary.items(),
            "has_relations": summary.relations > 0,
            "blockers": person_deletion.blockers(person),
            "lookalikes": person_deletion.lookalikes(person),
            "keep_days": settings.DELETED_PERSON_KEEP_DAYS,
            "next": request.GET.get("next", ""),
        },
    )


@admin_required
def people_cleanup(request):
    """«Limpiar personas»: candidates (or stale provisional people) and the bin."""
    tab = request.GET.get("tab", "candidates")
    context = {"tab": tab, "bin_count": person_deletion.bin_entries().count()}
    if tab == "bin":
        context["entries"] = person_deletion.bin_entries()[:200]
        context["keep_days"] = settings.DELETED_PERSON_KEEP_DAYS
    elif tab == "provisional":
        context["people"] = list(person_deletion.stale_provisional()[:200])
    elif tab == "sex":
        context["people"] = list(
            person_details.undecided_sex(request.session.get(SEX_SKIPPED, []))[:200]
        )
    else:
        context["people"] = list(person_deletion.candidates()[:200])
    if "people" in context:
        avatars_by_person = avatars.avatar_faces([p.pk for p in context["people"]])
        for person in context["people"]:
            person.avatar_id = avatars_by_person.get(person.pk)
    context["candidate_count"] = (
        len(context["people"]) if tab == "candidates" else person_deletion.candidate_count()
    )
    context["sex_count"] = person_details.undecided_sex(
        request.session.get(SEX_SKIPPED, [])
    ).count()
    return render(request, "catalog/admin/people_cleanup.html", context)


SEX_SKIPPED = "people_sex_skipped"


@admin_required
@require_POST
def person_sex(request, pk):
    """«Personas sin sexo»: Femenino / Masculino in one tap, or «Saltar» (for this session)."""
    person = get_object_or_404(Person.objects.active(), pk=pk)
    sex = request.POST.get("sex", "")
    if sex == "skip":
        request.session[SEX_SKIPPED] = [*request.session.get(SEX_SKIPPED, []), person.pk]
    else:
        try:
            person_details.set_sex(request.user, person, sex)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
    return redirect(reverse("admin_people_cleanup") + "?tab=sex")


@admin_required
@require_POST
def person_keep(request, pk):
    person = get_object_or_404(Person.objects.active(), pk=pk)
    person_deletion.keep(request.user, person)
    messages.success(request, _("%(name)s ya no saldrá como candidata.") % {"name": person})
    return redirect("admin_people_cleanup")


@admin_required
def people_bulk_delete(request):
    """?ids=… (GET, or POST from the list): the confirmation with the impact of all of
    them. POST with confirm=1: delete."""
    source = request.POST if request.method == "POST" else request.GET
    people = list(Person.objects.active().filter(pk__in=_ids(source.getlist("ids"))))
    if not people:
        messages.info(request, _("Elige al menos una persona."))
        return redirect("admin_people_cleanup")
    if request.method == "POST" and request.POST.get("confirm") == "1":
        result = person_deletion.delete_many(
            request.user, people, ignore_faces=request.POST.get("ignore_faces") == "1"
        )
        if result.deleted:
            messages.success(
                request,
                ngettext(
                    "%(count)d persona eliminada. Puedes recuperarla desde la papelera.",
                    "%(count)d personas eliminadas. Puedes recuperarlas desde la papelera.",
                    len(result.deleted),
                )
                % {"count": len(result.deleted)},
            )
        for person, reasons in result.skipped:
            messages.warning(
                request,
                _("No se eliminó a %(name)s: %(reason)s")
                % {"name": person.shown_name, "reason": " ".join(reasons)},
            )
        return redirect("admin_people_cleanup")
    total, skipped = person_deletion.batch_impact(people)
    skipped_ids = {person.pk for person, _found in skipped}
    return render(
        request,
        "catalog/admin/people_bulk_delete.html",
        {
            "people": [p for p in people if p.pk not in skipped_ids],
            "skipped": skipped,
            "impact": total.items(),
            "keep_days": settings.DELETED_PERSON_KEEP_DAYS,
        },
    )


@admin_required
@require_POST
def person_restore(request, pk):
    record = get_object_or_404(DeletedPerson, pk=pk, restored_at__isnull=True)
    try:
        person, missing = person_deletion.restore(request.user, record)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(reverse("admin_people_cleanup") + "?tab=bin")
    messages.success(request, _("%(name)s ha vuelto.") % {"name": person.shown_name})
    for line in missing:
        messages.info(request, line)
    return redirect("person_detail", pk=person.pk)


@admin_required
@require_POST
def face_ignore(request, face_pk):
    """«No sugerir esta cara» / «Volver a sugerirla» from the photo page."""
    from catalog.views import _run

    face = get_object_or_404(Face, pk=face_pk)
    if request.POST.get("ignored") == "0":
        action = lambda: person_deletion.unignore_face(request.user, face)  # noqa: E731
    else:
        action = lambda: person_deletion.ignore_face(request.user, face)  # noqa: E731
    return _run(request, face.photo, action)
