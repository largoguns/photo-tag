"""Administración → «Origen y colaboración» (docs/spec/admin-stats.md): how many photos
come in by each way and who collaborates. Aggregates only, a few queries per block, and
cached for 5 minutes per period in the per-process cache."""

import datetime

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import Count, Max, Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from catalog.models import Anecdote, Answer, Photo, PhotoStory, Proposal, Vote
from catalog.services import photo_origin

PERIODS = {"30d": _("30 días"), "year": _("Este año"), "all": _("Todo")}
DEFAULT_PERIOD = "all"
CACHE_SECONDS = 300
CACHE_KEY = "admin_stats:{period}"
ACCURACY_MIN_VOTES = 10  # fewer closed votes: «—»
ACCURACY_WARN = 80  # below this, in amber

# Columns of «Colaboración por usuario» that can be sorted, and the default.
SORT_KEYS = (
    "name",
    "faces",
    "proposals",
    "votes",
    "accuracy",
    "stories",
    "anecdotes",
    "answers",
    "points",
    "last",
)
DEFAULT_SORT = "points"
PHONE_SORTS = ("points", "votes", "faces")  # the phone's small selector


def period_or_default(value):
    return value if value in PERIODS else DEFAULT_PERIOD


def since(period, now=None):
    """The start of `period`, or None for «Todo»."""
    now = now or timezone.now()
    if period == "30d":
        return now - datetime.timedelta(days=30)
    if period == "year":
        local = timezone.localtime(now)
        return local.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    return None


def stats(period, refresh=False):
    """The page's figures for `period`, from the cache unless `refresh`."""
    period = period_or_default(period)
    key = CACHE_KEY.format(period=period)
    if refresh:
        cache.delete(key)
    data = cache.get(key)
    if data is None:
        data = compute(period)
        cache.set(key, data, CACHE_SECONDS)
    return data


def compute(period, now=None):
    now = now or timezone.now()
    start = since(period, now)
    return {
        "period": period,
        "computed_at": now,
        "origin": _origin_block(start, now),
        "uploads": _uploads_block(start),
        "summary": _summary_block(now),
        "people": _people_block(start),
    }


# --- 3.1 Origin of the photos ------------------------------------------------------------


def _origin_block(start, now):
    photos = Photo.objects.visible()
    total = photos.count()
    week = photos.filter(scan__processed_at__gte=now - datetime.timedelta(days=7)).count()
    uploaded = photos if start is None else photos.filter(scan__processed_at__gte=start)
    rows = (
        photo_origin.with_origin(uploaded.order_by())
        .values("origin")
        .annotate(n=Count("pk"), scans=Count("scan", distinct=True))
    )
    found = {row["origin"]: row for row in rows}
    period_total = sum(row["n"] for row in found.values())
    cards = []
    for key in photo_origin.ORIGINS:
        row = found.get(key, {"n": 0, "scans": 0})
        cards.append(
            {
                "key": key,
                "icon": photo_origin.ICONS[key],
                "count": row["n"],
                "scans": row["scans"],
                "percent": round(100 * row["n"] / period_total) if period_total else 0,
                "url": f"{reverse('gallery')}?origin={key}",
            }
        )
    return {"total": total, "week": week, "period_total": period_total, "cards": cards}


def decorate(data):
    """The cached figures with the texts of the viewer's language (the cache is shared)."""
    data = {**data, "origin": {**data["origin"]}}
    cards = []
    for card in data["origin"]["cards"]:
        key = card["key"]
        if key == photo_origin.SCAN:
            subtitle = ngettext("de %(count)s escaneo", "de %(count)s escaneos", card["scans"]) % {
                "count": card["scans"]
            }
        elif key == photo_origin.MOBILE:
            subtitle = str(_("sueltas y páginas de álbum"))
        else:
            subtitle = str(_("archivos digitales y fotos sueltas"))
        cards.append({**card, "label": str(photo_origin.LABELS[key]), "subtitle": subtitle})
    data["origin"]["cards"] = cards
    data["origin"]["bar_label"] = str(_("Reparto: %(parts)s")) % {
        "parts": ", ".join(f"{card['percent']} % {card['label'].lower()}" for card in cards)
    }
    return data


# --- 3.2 Uploads by user -----------------------------------------------------------------


def _gallery_url(origin=None, uploader=None):
    params = []
    if origin:
        params.append(f"origin={origin}")
    if uploader:
        params.append(f"uploader={uploader}")
    return f"{reverse('gallery')}?{'&'.join(params)}"


def _uploads_block(start):
    photos = Photo.objects.visible()
    if start is not None:
        photos = photos.filter(scan__processed_at__gte=start)
    rows = (
        photo_origin.with_origin(photos.order_by())
        .values("scan__uploaded_by", "origin")
        .annotate(n=Count("pk"), last=Max("scan__processed_at"))
    )
    by_user = {}
    for row in rows:
        entry = by_user.setdefault(
            row["scan__uploaded_by"], {**dict.fromkeys(photo_origin.ORIGINS, 0), "last": None}
        )
        entry[row["origin"]] = row["n"]
        if entry["last"] is None or (row["last"] and row["last"] > entry["last"]):
            entry["last"] = row["last"]
    users = get_user_model().objects.in_bulk([pk for pk in by_user if pk is not None])
    table = []
    for pk, entry in by_user.items():
        user = users.get(pk)
        uploader = str(pk) if pk is not None else photo_origin.SCANNER
        table.append(
            {
                "user_id": pk,
                "name": user.get_display_name() if user else "",
                "avatar_face_id": user.avatar_face_id if user else None,
                "scanner": pk is None,
                "cells": [
                    {"key": key, "count": entry[key], "url": _gallery_url(key, uploader)}
                    for key in photo_origin.ORIGINS
                ],
                "total": sum(entry[key] for key in photo_origin.ORIGINS),
                "total_url": _gallery_url(uploader=uploader),
                "last": entry["last"],
            }
        )
    table.sort(key=lambda row: (-row["total"], row["scanner"], row["name"].lower()))
    totals = [sum(row["cells"][i]["count"] for row in table) for i in range(3)]
    return {
        "rows": table,
        "totals": [
            {"count": count, "url": _gallery_url(key)}
            for count, key in zip(totals, photo_origin.ORIGINS, strict=True)
        ],
        "total": sum(totals),
    }


# --- 3.3 Collaboration (summary) ---------------------------------------------------------


def _activity_ids(start):
    """Ids of the users with any activity since `start`."""
    ids = set()
    ids.update(Vote.objects.filter(created_at__gte=start).values_list("user_id", flat=True))
    ids.update(Proposal.objects.filter(created_at__gte=start).values_list("author_id", flat=True))
    ids.update(PhotoStory.objects.filter(created_at__gte=start).values_list("author_id", flat=True))
    ids.update(Anecdote.objects.filter(created_at__gte=start).values_list("author_id", flat=True))
    ids.update(Answer.objects.filter(created_at__gte=start).values_list("author_id", flat=True))
    ids.discard(None)
    return ids


def _summary_block(now):
    photos = Photo.objects.visible()
    total = photos.count()
    catalogued = photos.filter(status=Photo.Status.CATALOGED).count()  # as in Inicio
    month = timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    active = set(get_user_model().objects.filter(is_active=True).values_list("pk", flat=True))
    return {
        "catalogued": catalogued,
        "total": total,
        "percent": round(100 * catalogued / total) if total else 0,
        "open": Proposal.objects.filter(status=Proposal.Status.OPEN).count(),
        "active_month": len(_activity_ids(month) & active),
        "active_users": len(active),
    }


# --- 3.4 Collaboration by user -----------------------------------------------------------


def _in_period(queryset, start, field="created_at"):
    return queryset if start is None else queryset.filter(**{f"{field}__gte": start})


def _people_block(start):
    """One row per active user, with the period's figures (a query per kind of activity,
    never one per user)."""
    from gamification.models import ScoreEvent

    accepted, rejected = Proposal.Status.ACCEPTED, Proposal.Status.REJECTED
    proposals = {
        row["author"]: row
        for row in _in_period(Proposal.objects.order_by(), start)
        .values("author")
        .annotate(
            proposals=Count("pk"),
            faces=Count("pk", filter=Q(kind=Proposal.Kind.FACE_IDENTITY, status=accepted)),
            last=Max("created_at"),
        )
    }
    votes = {
        row["user"]: row
        for row in _in_period(Vote.objects.order_by(), start)
        .values("user")
        .annotate(
            votes=Count("pk"),
            closed=Count("pk", filter=Q(proposal__status__in=(accepted, rejected))),
            right=Count(
                "pk",
                filter=Q(value=Vote.UP, proposal__status=accepted)
                | Q(value=Vote.DOWN, proposal__status=rejected),
            ),
            last=Max("created_at"),
        )
    }

    def by_author(rows):
        return {
            row["author"]: row
            for row in _in_period(rows.order_by(), start)
            .values("author")
            .annotate(n=Count("pk"), last=Max("created_at"))
        }

    stories = by_author(PhotoStory.objects.exclude(status=PhotoStory.Status.DRAFT))
    anecdotes = by_author(Anecdote.objects)
    answers = by_author(Answer.objects)
    points = {
        row["user"]: row
        for row in _in_period(ScoreEvent.objects.order_by(), start)
        .values("user")
        .annotate(points=Sum("points"), last=Max("created_at"))
    }
    rows = []
    for user in get_user_model().objects.filter(is_active=True).order_by("pk"):
        pk = user.pk
        vote = votes.get(pk, {})
        closed = vote.get("closed", 0)
        accuracy = round(100 * vote["right"] / closed) if closed >= ACCURACY_MIN_VOTES else None
        dates = [
            source.get(pk, {}).get("last")
            for source in (proposals, votes, stories, anecdotes, answers, points)
        ]
        dates = [date for date in dates if date]
        row = {
            "user_id": pk,
            "name": user.get_display_name(),
            "avatar_face_id": user.avatar_face_id,
            "faces": proposals.get(pk, {}).get("faces", 0),
            "proposals": proposals.get(pk, {}).get("proposals", 0),
            "votes": vote.get("votes", 0),
            "accuracy": accuracy,
            "accuracy_warn": accuracy is not None and accuracy < ACCURACY_WARN,
            "stories": stories.get(pk, {}).get("n", 0),
            "anecdotes": anecdotes.get(pk, {}).get("n", 0),
            "answers": answers.get(pk, {}).get("n", 0),
            "points": points.get(pk, {}).get("points") or 0,
            "last": max(dates) if dates else None,
        }
        row["idle"] = row["last"] is None
        rows.append(row)
    return rows


def sorted_people(rows, sort, direction):
    """The rows sorted by `sort` ("asc"/"desc"); the users with nothing in the period go
    last, by name, whatever the order."""
    sort = sort if sort in SORT_KEYS else DEFAULT_SORT
    reverse_ = direction != "asc"
    busy = [row for row in rows if not row["idle"]]
    idle = sorted((row for row in rows if row["idle"]), key=lambda row: row["name"].lower())

    def key(row):
        value = row[sort]
        if sort == "name":
            return (0, value.lower())
        if value is None:  # «—» always after the numbers
            return (1, 0) if not reverse_ else (-1, 0)
        if isinstance(value, datetime.datetime):
            value = value.timestamp()
        return (0, value)

    busy.sort(key=lambda row: row["name"].lower())
    busy.sort(key=key, reverse=reverse_)
    return busy + idle


def relative_day(moment, now=None):
    """«hoy», «ayer», «hace 3 d», «hace 2 sem», «hace 1 mes», «hace 2 años»; «—» empty."""
    from django.utils.translation import gettext

    if not moment:
        return "—"
    today = timezone.localdate(now or timezone.now())
    days = (today - timezone.localtime(moment).date()).days
    if days <= 0:
        return gettext("hoy")
    if days == 1:
        return gettext("ayer")
    if days < 14:
        return gettext("hace %(n)s d") % {"n": days}
    if days < 60:
        return gettext("hace %(n)s sem") % {"n": days // 7}
    if days < 365:
        months = days // 30
        return ngettext("hace %(n)s mes", "hace %(n)s meses", months) % {"n": months}
    years = days // 365
    return ngettext("hace %(n)s año", "hace %(n)s años", years) % {"n": years}
