"""Administración → «Origen y colaboración» (docs/spec/admin-stats.md)."""

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog.services import admin_stats


@admin_required
def admin_stats_page(request):
    period = admin_stats.period_or_default(request.GET.get("period", ""))
    sort = request.GET.get("sort", admin_stats.DEFAULT_SORT)
    if sort not in admin_stats.SORT_KEYS:
        sort = admin_stats.DEFAULT_SORT
    direction = "asc" if request.GET.get("dir") == "asc" else "desc"
    data = admin_stats.decorate(admin_stats.stats(period))
    people = admin_stats.sorted_people(data["people"], sort, direction)
    for row in people:
        row["last_text"] = admin_stats.relative_day(row["last"])
    for row in data["uploads"]["rows"]:
        row["last_text"] = admin_stats.relative_day(row["last"])
    columns = [
        ("faces", _("Caras identificadas")),
        ("proposals", _("Propuestas")),
        ("votes", _("Votos")),
        ("accuracy", _("Acierto")),
        ("stories", _("Historias")),
        ("anecdotes", _("Anécdotas")),
        ("answers", _("Preguntas respondidas")),
        ("points", _("Puntos")),
        ("last", _("Última actividad")),
    ]
    headers = []
    for key, label in [("name", _("Usuario")), *columns]:
        current = key == sort
        # A click on the current column turns the order round; on another, the larger first
        # (the name, A to Z).
        next_dir = (
            ("asc" if direction == "desc" else "desc")
            if current
            else ("asc" if key == "name" else "desc")
        )
        headers.append(
            {
                "key": key,
                "label": label,
                "url": f"?period={period}&sort={key}&dir={next_dir}",
                "aria_sort": ("ascending" if direction == "asc" else "descending")
                if current
                else "none",
            }
        )
    minutes = int((admin_stats.timezone.now() - data["computed_at"]).total_seconds() // 60)
    return render(
        request,
        "catalog/admin/stats.html",
        {
            "data": data,
            "people": people,
            "headers": headers,
            "period": period,
            "periods": admin_stats.PERIODS.items(),
            "sort": sort,
            "direction": direction,
            "phone_sorts": [
                (key, label) for key, label in columns if key in admin_stats.PHONE_SORTS
            ],
            "minutes": minutes,
            "accuracy_min": admin_stats.ACCURACY_MIN_VOTES,
        },
    )


@admin_required
@require_POST
def admin_stats_refresh(request):
    """«Recalcular»: the period's figures again, now."""
    period = admin_stats.period_or_default(request.POST.get("period", ""))
    admin_stats.stats(period, refresh=True)
    messages.success(request, _("Cifras recalculadas."))
    return redirect(f"{reverse('admin_stats')}?period={period}")
