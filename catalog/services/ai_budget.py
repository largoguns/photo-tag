"""The monthly budget of the paid AI engine (docs/spec/ai-editing-gemini.md, «Presupuesto»).

Spent this month = what was charged (the real cost when the provider said it, else the
estimate) plus what is reserved, in the calendar month of TIME_ZONE. Nothing is sent
without a reservation, and a reservation that would go over GEMINI_MONTHLY_BUDGET_USD is
refused. The check and the reservation happen in one transaction holding the provider's
status row, so two requests cannot both slip in.
"""

from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from catalog.models import AiProviderStatus, AiUsage

PROVIDER = "gemini"
Usage = AiUsage.Status


def status_row(provider=PROVIDER):
    row, _created = AiProviderStatus.objects.get_or_create(provider=provider)
    return row


def month_start(now=None):
    local = timezone.localtime(now or timezone.now())
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def next_month(now=None):
    start = month_start(now)
    year, month = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    return start.replace(year=year, month=month)


def _sum(rows, field):
    return float(rows.aggregate(total=Sum(field))["total"] or 0)


def spent(now=None, provider=PROVIDER):
    """(charged, reserved) this month, in USD."""
    rows = AiUsage.objects.filter(provider=provider, created_at__gte=month_start(now))
    charged = rows.filter(status=Usage.CHARGED)
    real = _sum(charged.filter(real__isnull=False), "real")
    estimated = _sum(charged.filter(real__isnull=True), "estimated")
    reserved = _sum(rows.filter(status=Usage.RESERVED), "estimated")
    return round(real + estimated, 4), round(reserved, 4)


def budget():
    """The monthly budget: the worker's setting (only the worker has the variables of the
    engine); `web` reads the one the worker wrote in the status row."""
    if settings.GEMINI_API_KEY:
        return float(settings.GEMINI_MONTHLY_BUDGET_USD)
    row = AiProviderStatus.objects.filter(provider=PROVIDER).first()
    return (
        float(row.budget)
        if row is not None and row.configured
        else float(settings.GEMINI_MONTHLY_BUDGET_USD)
    )


def remaining(now=None):
    charged, reserved = spent(now)
    return max(0.0, round(budget() - charged - reserved, 4))


def fits(amount, now=None):
    return amount <= remaining(now) + 1e-9


def reserve(
    *,
    model,
    operation,
    size,
    batched,
    estimate,
    job=None,
    trial=None,
    batch=None,
    limit=None,
    now=None,
):
    """A reservation of `estimate` USD, or None if it does not fit in what is left."""
    limit = float(settings.GEMINI_MONTHLY_BUDGET_USD if limit is None else limit)
    with transaction.atomic():
        AiProviderStatus.objects.select_for_update().filter(pk=status_row().pk).first()
        charged, reserved = spent(now)
        if charged + reserved + estimate > limit + 1e-9:
            return None
        return AiUsage.objects.create(
            job=job,
            trial=trial,
            batch=batch,
            photo_id_ref=job.photo_id if job is not None else None,
            provider=PROVIDER,
            model=model,
            operation=operation,
            size=size,
            batched=batched,
            estimated=estimate,
            created_at=now or timezone.now(),
        )


def charge(usage, real=None, error=""):
    """The request was answered: it costs the real amount if known (else the estimate)."""
    AiUsage.objects.filter(pk=usage.pk).update(
        status=Usage.CHARGED, real=real, error=error[:2000], settled_at=timezone.now()
    )
    usage.refresh_from_db()
    return usage


def release(usage, error=""):
    """Nothing was charged: the reservation goes back to the budget."""
    AiUsage.objects.filter(pk=usage.pk, status=Usage.RESERVED).update(
        status=Usage.RELEASED, error=error[:2000], settled_at=timezone.now()
    )
    usage.refresh_from_db()
    return usage


def release_job(job, error=""):
    for usage in AiUsage.objects.filter(job=job, status=Usage.RESERVED):
        release(usage, error)


def history(months=6, now=None):
    """[(first day of the month, spent)] of the last months, the current one first."""
    rows = []
    start = month_start(now)
    for _index in range(months):
        end = next_month(start)
        usage = AiUsage.objects.filter(
            provider=PROVIDER, created_at__gte=start, created_at__lt=end
        ).exclude(status=Usage.RELEASED)
        total = sum(row.amount for row in usage)
        rows.append((start, round(total, 2)))
        previous = start.month - 1 or 12
        start = start.replace(year=start.year - (start.month == 1), month=previous)
    return rows


def month_date(value):
    """A datetime of the first day of a month, for the labels."""
    return datetime(value.year, value.month, 1)
