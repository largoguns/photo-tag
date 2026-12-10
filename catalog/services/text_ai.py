"""The text AI engine as the application uses it (docs/spec/anecdote-voice-and-question.md,
«Motor de texto»): one request at a time with its accounting, its own pause and status row
(`AiProviderStatus.provider = "text"`, apart from the image engine) and «Probar».

- «openai» (OmniRoute or any OpenAI-compatible endpoint): free; the requests are counted
  against TEXT_AI_DAILY_MAX, not against the paid budget.
- «gemini»: reserved and charged in the paid AI budget, as the image requests.
Each request leaves an AiUsage row (provider "text" with «openai») for the panel.
"""

import hashlib
import logging
import time as clock
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import AiProviderStatus, AiUsage
from catalog.services import ai_budget

logger = logging.getLogger("catalog")

ROW = "text"
Pause = AiProviderStatus.Pause

# The fixed example «Probar» sends (already masked): touches no anecdote.
TEST_WAIT = timedelta(minutes=3)
TEST_COUNT = 3
TEST_TEXT = (
    "Volvían de fiesta ███, ███ y yo. Al entrar en la cocina vieron que había una empanada de "
    "carne del tamaño de la bandeja del horno. Se sentaron a probarla «solo un trocito» y la "
    "empanada no llegó viva al día siguiente."
)


class Stop(Exception):
    """Nothing came back: `reason` is budget, limit, paused, transient or refused."""

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@dataclass
class Answer:
    text: str
    engine: str  # «openai:groq/openai/gpt-oss-120b», «gemini:gemini-3.1-flash-lite»
    seconds: float
    tokens_in: int = 0
    tokens_out: int = 0
    info: dict = field(default_factory=dict)


def status_row():
    row, _created = AiProviderStatus.objects.get_or_create(provider=ROW)
    return row


def paused(row=None, now=None):
    """(reason, message) while the text engine is paused, else ("", "")."""
    row = row or status_row()
    if not row.paused_reason:
        return "", ""
    if row.paused_until is not None and (now or timezone.now()) >= row.paused_until:
        return "", ""
    return row.paused_reason, row.paused_message


def available(now=None):
    """`web`: the worker said the text engine works, and it is not paused."""
    row = AiProviderStatus.objects.filter(provider=ROW).first()
    return bool(row is not None and row.configured and not paused(row, now)[0])


def _fingerprint():
    raw = "|".join(
        [
            settings.TEXT_AI_ENGINE,
            settings.TEXT_AI_BASE_URL,
            settings.TEXT_AI_API_KEY,
            settings.TEXT_AI_MODEL,
            settings.GEMINI_TEXT_MODEL,
            settings.GEMINI_API_KEY,
        ]
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def _host(url):
    """Only the host of the endpoint, for the panel (never the whole URL)."""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def refresh_status(now=None):
    """Worker: what the text engine is, written for `web`. A new configuration (another
    key, model or endpoint) lifts a pause of the old one."""
    from scanner.services import text_ai

    now = now or timezone.now()
    row = status_row()
    engine_name = (settings.TEXT_AI_ENGINE or "off").strip().lower()
    problem = text_ai.config_problem()
    engine = text_ai.get_engine()
    fingerprint = _fingerprint()
    if row.paused_reason and fingerprint != row.key_fingerprint:
        _unpause(row)
    row.key_fingerprint = fingerprint
    row.configured = engine is not None
    test = (row.models_info or {}).get("test")
    row.models_info = {
        "engine": getattr(engine, "name", engine_name),
        "model": getattr(engine, "model", ""),
        "host": _host(settings.TEXT_AI_BASE_URL) if engine_name == "openai" else "",
        "problem": problem,
        "daily_max": settings.TEXT_AI_DAILY_MAX if engine_name == "openai" else 0,
    }
    if test:
        row.models_info["test"] = test
    row.updated_at = now
    row.save()
    return row


def warn_configuration():
    """At the worker's start-up: a text engine asked for but not configured is said."""
    from scanner.services import text_ai

    problem = text_ai.config_problem()
    if problem:
        logger.warning("event=text_ai_not_configured detail=%s", problem)
    return problem


def _unpause(row):
    row.paused_reason, row.paused_until, row.paused_message = "", None, ""


def pause(row, error, now=None):
    """The text engine stops (only it: the image engine goes on). Bad key or model: until
    the configuration changes or an administrator resumes it; no quota: until tomorrow."""
    from scanner.services.ai_edit import base

    now = now or timezone.now()
    if isinstance(error, (base.QuotaExceeded, base.NoCredit)):
        local = timezone.localtime(now)
        until = timezone.make_aware(
            datetime.combine(local.date() + timedelta(days=1), time(0)), local.tzinfo
        )
        reason = Pause.QUOTA
    else:
        reason, until = (Pause.AUTH if isinstance(error, base.AuthError) else Pause.CONFIG), None
    row.paused_reason, row.paused_until = reason, until
    row.paused_message = str(error)[:500]
    row.save(update_fields=["paused_reason", "paused_until", "paused_message"])
    logger.warning("event=text_ai_paused reason=%s", reason)


def resume(user):
    if not (user and user.is_catalog_admin):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied
    row = status_row()
    _unpause(row)
    row.save(update_fields=["paused_reason", "paused_until", "paused_message"])
    audit.log(user, "text_ai.resume", None)
    return row


def _today_start(now=None):
    local = timezone.localtime(now or timezone.now())
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def requests_today(now=None):
    """Requests to the free engine today (every one counts, failed or not)."""
    return AiUsage.objects.filter(provider=ROW, created_at__gte=_today_start(now)).count()


def label(engine, info):
    """What read the text: «openai:groq/openai/gpt-oss-120b» or «gemini:gemini-…»."""
    provider = info.get("x-omniroute-provider", "")
    model = info.get("x-omniroute-model") or info.get("model") or engine.model
    detail = f"{provider}/{model}" if provider else model
    return f"{engine.name}:{detail}"[:120]


def _reserve(engine, operation, user_text, now):
    """The accounting row of one request, or Stop: the daily maximum (free engine) or the
    budget (Gemini)."""
    if engine.paid:
        from scanner.services.ai_edit.gemini import TEXT_MAX_TOKENS

        usage = ai_budget.reserve(
            model=engine.model,
            operation=operation,
            size="",
            batched=False,
            estimate=engine.cost(len(user_text) // 3 + 400, TEXT_MAX_TOKENS),
            now=now,
        )
        if usage is None:
            raise Stop("budget")
        return usage
    with transaction.atomic():
        AiProviderStatus.objects.select_for_update().filter(pk=status_row().pk).first()
        if requests_today(now) >= settings.TEXT_AI_DAILY_MAX:
            raise Stop("limit")
        return AiUsage.objects.create(
            provider=ROW,
            model=engine.model[:80],
            operation=operation,
            size="",
            batched=False,
            estimated=0,
            created_at=now or timezone.now(),
        )


def ask(engine, system, user_text, operation, now=None, row=None):
    """One request to the text engine → Answer, or raises Stop. Never logs what is sent."""
    from scanner.services.ai_edit import base

    row = row or status_row()
    if paused(row, now)[0]:
        raise Stop("paused")
    usage = _reserve(engine, operation, user_text, now)
    started = clock.monotonic()
    try:
        text, tokens_in, tokens_out, info = engine.text(system, user_text)
    except base.AiEditError as exc:
        ai_budget.release(usage, str(exc)[:300])
        if exc.pause:
            pause(row, exc, now)
            raise Stop("paused", str(exc)) from None
        if isinstance(exc, base.Refused):
            raise Stop("refused", str(exc)) from None
        raise Stop("transient", str(exc)) from None
    seconds = round(clock.monotonic() - started, 2)
    ai_budget.charge(usage, real=engine.cost(tokens_in, tokens_out))
    return Answer(
        text=text.strip(),
        engine=label(engine, info or {}),
        seconds=seconds,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        info=info or {},
    )


# ---------------------------------------------------------------------------
# «Probar»
# ---------------------------------------------------------------------------


def request_test(user):
    """«Probar»: the worker sends the fixed example on its next turn."""
    if not (user and user.is_catalog_admin):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied
    AiProviderStatus.objects.filter(pk=status_row().pk).update(check_requested_at=timezone.now())


def run_test_if_asked(now=None):
    """Worker: answer «Probar» with the fixed example (it touches no anecdote)."""
    from catalog.services import anecdote_question
    from scanner.services import text_ai

    now = now or timezone.now()
    row = status_row()
    asked = row.check_requested_at and (
        row.checked_at is None or row.check_requested_at > row.checked_at
    )
    if not asked:
        return None
    row.checked_at = now
    engine = text_ai.get_engine()
    result = {"at": now.isoformat()}
    if engine is None:
        result |= {"ok": False, "message": _("Desactivada")}
    else:
        try:
            answer = ask(
                engine,
                anecdote_question.SYSTEM,
                anecdote_question.user_message(TEST_COUNT, TEST_TEXT),
                "text_test",
                now,
                row,
            )
        except Stop as stop:
            result |= {"ok": False, "message": stop.detail or stop.reason}
        else:
            result |= {
                "ok": True,
                "question": answer.text[:200],
                "engine": answer.engine,
                "seconds": answer.seconds,
            }
    row.refresh_from_db()
    row.checked_at = now
    info = dict(row.models_info or {})
    info["test"] = result
    row.models_info = info
    row.save(update_fields=["checked_at", "models_info"])
    return result


def panel(now=None):
    """Administración → «IA de texto»: engine and model (no URL, no key), state, today's
    requests and the last questions."""
    from catalog.models import Anecdote

    now = now or timezone.now()
    row = AiProviderStatus.objects.filter(provider=ROW).first()
    info = (row.models_info or {}) if row else {}
    reason, message = paused(row, now) if row else ("", "")
    test_pending = bool(
        row
        and row.check_requested_at
        and (row.checked_at is None or row.check_requested_at > row.checked_at)
    )
    if row is None or not row.configured:
        state = "off"
    elif reason:
        state = "paused"
    else:
        state = "ready"
    return {
        "state": state,
        "engine": info.get("engine", ""),
        "model": info.get("model", ""),
        "host": info.get("host", ""),
        "problem": info.get("problem", ""),
        "paused_message": message,
        "today": requests_today(now),
        "daily_max": info.get("daily_max", 0),
        "test": info.get("test"),
        "test_pending": test_pending,
        # The worker has not answered in 3 minutes: it is stopped or stuck.
        "test_stale": test_pending and row.check_requested_at < now - TEST_WAIT,
        "recent": list(
            Anecdote.objects.filter(
                question_source=Anecdote.QuestionSource.AI,
                question_status=Anecdote.QuestionStatus.READY,
            )
            .exclude(question_engine="")
            .order_by("-question_generated_at", "-pk")[:5]
        ),
    }
