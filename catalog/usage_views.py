"""Feature usage (docs/spec/feature-usage.md): the browser's events, the panel in
Administration and the answers to the question in Inicio."""

import json

from django.contrib.auth import get_user_model
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from catalog.models import UsageQuestion
from catalog.services import feature_usage
from phototag import features


@require_POST
def usage_events(request):
    """POST /usage/ from PhotoTag.track (sendBeacon): `events`, a JSON list of names.
    Only the events of the catalogue count, at most 50 per request."""
    try:
        names = json.loads(request.POST.get("events") or "[]")
    except ValueError:
        return HttpResponseBadRequest()
    if not isinstance(names, list):
        return HttpResponseBadRequest()
    feature_usage.record_events(request.user, names)
    return HttpResponse(status=204)


def _period(request):
    period = request.GET.get("period", feature_usage.DEFAULT_PERIOD)
    return period if period in feature_usage.PERIODS else feature_usage.DEFAULT_PERIOD


@admin_required
def usage_panel(request):
    """Administración → Sistema → «Uso de funcionalidades»."""
    everyone = request.GET.get("everyone") == "1"
    period = _period(request)
    return render(
        request,
        "catalog/admin/usage.html",
        {
            "panel": feature_usage.panel(period, everyone=everyone),
            "period": period,
            "everyone": everyone,
            "periods": feature_usage.PERIODS,
        },
    )


@admin_required
def usage_feature(request, key):
    if features.get(key) is None and not feature_usage.last_uses()[0].get(key):
        raise Http404
    everyone = request.GET.get("everyone") == "1"
    period = _period(request)
    return render(
        request,
        "catalog/admin/usage_feature.html",
        {
            **feature_usage.feature_detail(key, period, everyone=everyone),
            "period": period,
            "everyone": everyone,
        },
    )


@admin_required
def usage_user(request, pk):
    person = get_object_or_404(get_user_model(), pk=pk)
    period = _period(request)
    return render(
        request,
        "catalog/admin/usage_user.html",
        {**feature_usage.user_detail(person, period), "period": period},
    )


@require_POST
def usage_answer(request, pk):
    """The answer to «¿Has probado …?» in Inicio (HTMX): the card says thanks, or shows
    the feature's news («No sabía que existía»)."""
    question = feature_usage.answer(
        request.user, pk, request.POST.get("answer", ""), request.POST.get("text", "")
    )
    if question is None:
        question = get_object_or_404(UsageQuestion, pk=pk, user=request.user)
        if not question.answer:
            return HttpResponseBadRequest()
    entry = features.get(question.feature) or {}
    return render(
        request,
        "catalog/home/_usage_question.html",
        {
            "usage": feature_usage.card(question),
            "answered": True,
            "news": feature_usage.news_entry(entry)
            if question.answer == UsageQuestion.Answer.UNKNOWN
            else None,
        },
    )
