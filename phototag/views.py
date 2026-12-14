from django.contrib.auth.decorators import login_not_required
from django.db import connection
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.views.decorators.http import require_POST


@login_not_required
def healthz(request):
    """Liveness/readiness probe for the Docker healthcheck, always 200 while web and the
    database answer. It also says whether the worker beats, and since when, for deploy.sh;
    nothing else."""
    from scanner.models import WorkerHeartbeat

    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"status": "ok", **WorkerHeartbeat.status()})


# ---------------------------------------------------------------------------
# What's new (docs/spec/whats-new.md)
# ---------------------------------------------------------------------------


def whats_new(request):
    """Every entry, newest first, grouped by month. Opening it marks everything seen."""
    from itertools import groupby

    from django.shortcuts import render

    from phototag import whats_new as news

    entries = news.all_entries()
    months = [
        (month, list(group))
        for month, group in groupby(entries, key=lambda entry: entry["date"].replace(day=1))
    ]
    news.mark_seen(request.user)
    return render(request, "whats_new.html", {"months": months})


@require_POST
def whats_new_seen(request):
    """The window was closed (any way): the entries it showed are seen."""
    from phototag import whats_new as news

    try:
        seq = int(request.POST.get("seq", ""))
    except ValueError:
        return HttpResponseBadRequest()
    news.mark_seen(request.user, seq)
    return HttpResponse(status=204)
