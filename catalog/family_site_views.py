"""Administration → «Webs para la familia» (docs/spec/family-sites.md): the sites, their
review before each generation (tabs), exclusions, generating with the worker and the ZIP.
The rules live in catalog/services/family_sites.py and family_site_build.py."""

import datetime

from django.contrib import messages
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from accounts.services import audit
from catalog import presenters
from catalog.models import FamilySite, FamilySiteExclusion
from catalog.services import family_site_build, family_sites

TABS = ("resumen", "circulo", "fuera", "fotos", "nombres", "excluidas")


@admin_required
def site_list(request):
    sites = list(FamilySite.objects.prefetch_related("seeds"))
    return render(request, "catalog/admin/family_sites.html", {"sites": sites})


def _form_data(post):
    cutoff = post.get("cutoff_date") or None
    if cutoff:
        try:
            cutoff = datetime.date.fromisoformat(cutoff)
        except ValueError:
            cutoff = None
    return {
        "name": post.get("name", ""),
        "seeds": post.getlist("persons"),
        "include_ex_partners": bool(post.get("include_ex_partners")),
        "cutoff_date": cutoff,
        "exclude_undated": bool(post.get("exclude_undated")),
    }


@admin_required
def site_form(request, pk=None):
    site = get_object_or_404(FamilySite, pk=pk) if pk else None
    error = ""
    if request.method == "POST":
        try:
            site = family_sites.save(request.user, _form_data(request.POST), site)
        except family_sites.SiteError as exc:
            error = str(exc)
        else:
            return redirect("family_site", pk=site.pk)
    return render(
        request,
        "catalog/admin/family_site_form.html",
        {
            "site": site,
            "error": error,
            "seeds": list(site.seeds.all()) if site else [],
            "people_json": presenters.people_json(user=request.user),
            "data": request.POST if request.method == "POST" else None,
        },
    )


@admin_required
def site_review(request, pk):
    site = get_object_or_404(FamilySite, pk=pk)
    tab = request.GET.get("tab") if request.GET.get("tab") in TABS else "resumen"
    context = family_sites.review(site)
    photos = context["photos"]
    decade = request.GET.get("decade", "")
    event = request.GET.get("event", "")
    if tab == "fotos" and decade.isdigit():
        photos = [p for p in photos if p.decade == int(decade)]
    if tab == "fotos" and event:
        from catalog.models import PhotoEvent

        type_id, _sep, key = event.partition(":")
        ids = set(
            PhotoEvent.objects.filter(
                event_type_id=type_id if type_id.isdigit() else 0, description_key=key
            ).values_list("photo_id", flat=True)
        )
        photos = [p for p in photos if p.pk in ids]
    build = site.builds.first()
    return render(
        request,
        "catalog/admin/family_site.html",
        {
            **context,
            "site": site,
            "tab": tab,
            "tabs": [
                ("resumen", _("Resumen")),
                ("circulo", _("Círculo")),
                ("fuera", _("Con gente de fuera")),
                ("fotos", _("Todas las fotos")),
                ("nombres", _("Nombres")),
                ("excluidas", _("Excluidas")),
            ],
            "shown_photos": photos,
            "decade": decade,
            "event": event,
            "build": build,
            "has_zip": family_site_build.zip_path(site).exists(),
        },
    )


def _back(request, site):
    tab = request.POST.get("tab") if request.POST.get("tab") in TABS else "resumen"
    return redirect(f"{reverse('family_site', args=[site.pk])}?tab={tab}")


@admin_required
@require_POST
def site_exclude(request, pk):
    site = get_object_or_404(FamilySite, pk=pk)
    try:
        family_sites.exclude(request.user, site, request.POST.get("kind"), request.POST.get("key"))
    except family_sites.SiteError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Quitada de esta web."))
    return _back(request, site)


@admin_required
@require_POST
def site_include(request, pk, exclusion):
    site = get_object_or_404(FamilySite, pk=pk)
    get_object_or_404(FamilySiteExclusion, pk=exclusion, site=site)
    family_sites.include_again(request.user, site, exclusion)
    messages.success(request, _("Vuelve a estar incluida."))
    return _back(request, site)


@admin_required
@require_POST
def site_build(request, pk):
    site = get_object_or_404(FamilySite, pk=pk)
    family_sites.request_build(request.user, site)
    messages.success(request, _("Generando la web: el progreso sale aquí."))
    return redirect("family_site", pk=site.pk)


@admin_required
def site_progress(request, pk):
    """Polled by HTMX while the worker generates the site."""
    site = get_object_or_404(FamilySite, pk=pk)
    return render(
        request,
        "catalog/admin/_family_site_build.html",
        {
            "site": site,
            "build": site.builds.first(),
            "has_zip": family_site_build.zip_path(site).exists(),
        },
    )


@admin_required
def site_download(request, pk):
    site = get_object_or_404(FamilySite, pk=pk)
    path = family_site_build.zip_path(site)
    if not path.exists():
        raise Http404
    audit.log(request.user, "family_site.download", None, site=site.name)
    response = FileResponse(
        path.open("rb"), content_type="application/zip", as_attachment=True, filename=path.name
    )
    response["Cache-Control"] = "private, no-store"
    return response


@admin_required
@require_POST
def site_delete(request, pk):
    site = get_object_or_404(FamilySite, pk=pk)
    family_sites.delete(request.user, site)
    messages.success(
        request, _("Web borrada. Su carpeta se queda en la exportación hasta que la borres.")
    )
    return redirect("family_sites")
