"""The global search of the desktop top bar (docs/spec/desktop-layout.md, 1.2)."""

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.utils.html import format_html

from catalog.services import global_search


def global_search_view(request):
    """The results list under the search field (HTMX), up to 5 of each kind."""
    query = request.GET.get("q", "")
    return render(
        request,
        "_global_search_results.html",
        {"sections": global_search.search(request.user, query), "query": query.strip()},
    )


def nav_admin_alerts(request):
    """The badge beside «Administración» in the desktop drawer: how many «Requiere
    atención» alerts there are (asked by the drawer only on wide screens)."""
    if not request.user.is_catalog_admin:
        raise PermissionDenied
    from catalog.context_processors import admin_alert_count

    count = admin_alert_count(request.user)
    if not count:
        return HttpResponse("")
    return HttpResponse(format_html('<span class="nav-badge">{}</span>', count))
