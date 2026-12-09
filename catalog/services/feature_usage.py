"""Which features are used, by whom and how much, and why not (docs/spec/feature-usage.md).

Recording is one statement per request (an upsert of the user's row for that feature and
day), never what photo, text or search. The detail is kept USAGE_DETAIL_DAYS; a nightly
job folds older days into monthly totals. The panel, the report and the questions in Inicio
read both.
"""

import datetime
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Max
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from catalog.models import FeatureUsage, FeatureUsageMonthly, UsageQuestion
from phototag import features

logger = logging.getLogger("catalog.usage")

PERIODS = {"30": 30, "90": 90, "365": 365}  # «30 días», «90 días», «12 meses»
DEFAULT_PERIOD = "30"
CANDIDATE_AGE_DAYS = 60  # «Candidata a retirar»: released more than this long ago …
CANDIDATE_WINDOW_DAYS = 90  # … and used by at most CANDIDATE_MAX_PEOPLE in this window
CANDIDATE_MAX_PEOPLE = 1
NEW_DAYS = 30  # «Nueva»
ASK_MIN_ACTIVE_DAYS = 5
ASK_NEW_USER_DAYS = 7
EVENTS_MAX = 50  # per request to /usage/
WEEKS = 52


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


def record(user, feature, times=1, now=None):
    """Add `times` uses of `feature` to today's row of `user`: one statement. On the first
    use of the day it also notes when a question about it is followed by its use."""
    if not settings.USAGE_TRACKING or times < 1:
        return
    now = now or timezone.now()
    table = FeatureUsage._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} (user_id, feature, day, count, first_at, last_at) "  # noqa: S608
            "VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (user_id, feature, day) DO UPDATE "
            f"SET count = {table}.count + excluded.count, last_at = excluded.last_at "
            "RETURNING count",
            [user.pk, feature, timezone.localdate(now), times, now, now],
        )
        count = cursor.fetchone()[0]
    if count == times:  # the day's first use
        UsageQuestion.objects.filter(user=user, feature=feature, used_after__isnull=True).update(
            used_after=now
        )


def record_safely(user, feature, times=1):
    """record() that never breaks the request: a failure is logged and forgotten."""
    try:
        if connection.in_atomic_block:  # a failure must not spoil the request's transaction
            with transaction.atomic():
                record(user, feature, times)
        else:
            record(user, feature, times)
    except Exception:
        logger.exception("event=usage_record_failed feature=%s", feature)


def record_events(user, names):
    """Browser events (PhotoTag.track): only declared ones, at most EVENTS_MAX. Returns how
    many were counted."""
    counted = Counter()
    for name in list(names)[:EVENTS_MAX]:
        key = features.for_event(name) if isinstance(name, str) else None
        if key:
            counted[key] += 1
    for key, times in counted.items():
        record_safely(user, key, times)
    return sum(counted.values())


# ---------------------------------------------------------------------------
# Reading: who used what between two days
# ---------------------------------------------------------------------------


def _people(everyone=False):
    """Active users counted in the panel: collaborators, or everyone."""
    from accounts.models import Role, User

    users = User.objects.filter(is_active=True)
    if not everyone:
        users = users.filter(role=Role.COLLABORATOR)
    return list(users.order_by("display_name", "username"))


def _month(day):
    return day.replace(day=1)


@dataclass
class Use:
    uses: int = 0
    days: int = 0
    last: datetime.datetime | None = None

    def add(self, uses, days, last):
        self.uses += uses
        self.days += days
        if last and (self.last is None or last > self.last):
            self.last = last


def usage(start, end, user_ids=None):
    """{(user_id, feature): Use} between two days (both included), from the detail and,
    for the months it no longer covers, from the monthly totals."""
    found = defaultdict(Use)
    detail = FeatureUsage.objects.filter(day__gte=start, day__lte=end)
    monthly = FeatureUsageMonthly.objects.filter(month__gte=_month(start), month__lte=end)
    if user_ids is not None:
        detail = detail.filter(user_id__in=user_ids)
        monthly = monthly.filter(user_id__in=user_ids)
    for user_id, key, count, last in detail.values_list("user_id", "feature", "count", "last_at"):
        found[(user_id, key)].add(count, 1, last)
    for user_id, key, days, uses, last in monthly.values_list(
        "user_id", "feature", "days", "uses", "last_at"
    ):
        found[(user_id, key)].add(uses, days, last)
    return found


def last_uses(user_ids=None):
    """{feature: last time} and {(user_id, feature): last time} over all the data."""
    by_feature, by_user = {}, {}
    for model in (FeatureUsage, FeatureUsageMonthly):
        rows = model.objects.all()
        if user_ids is not None:
            rows = rows.filter(user_id__in=user_ids)
        for user_id, key, last in rows.values_list("user_id", "feature").annotate(
            last=Max("last_at")
        ):
            if last is None:
                continue
            if key not in by_feature or last > by_feature[key]:
                by_feature[key] = last
            if (user_id, key) not in by_user or last > by_user[(user_id, key)]:
                by_user[(user_id, key)] = last
    return by_feature, by_user


def period_days(period):
    return PERIODS.get(str(period), PERIODS[DEFAULT_PERIOD])


def _window(period, today):
    length = period_days(period)
    start = today - datetime.timedelta(days=length - 1)
    return start, today, length


# ---------------------------------------------------------------------------
# The panel
# ---------------------------------------------------------------------------


@dataclass
class FeatureRow:
    entry: dict
    key: str
    name: str
    icon: str
    area: str
    people: int = 0
    total: int = 0
    uses: int = 0
    days: int = 0
    previous: int = 0
    last: datetime.datetime | None = None
    candidate: bool = False
    new: bool = False
    retired: bool = False

    @property
    def percent(self):
        return round(100 * self.people / self.total) if self.total else 0

    @property
    def trend(self):
        """(arrow, percent) against the previous period of the same length."""
        if self.uses == self.previous:
            return "=", 0
        if not self.previous:
            return "↑", None  # nothing before: no percentage
        change = round(100 * (self.uses - self.previous) / self.previous)
        if change == 0:
            return "=", 0
        return ("↑" if change > 0 else "↓"), abs(change)


@dataclass
class Panel:
    period: str
    total: int
    areas: list = field(default_factory=list)  # [(area name, [FeatureRow])]
    retired: list = field(default_factory=list)
    by_all: int = 0
    by_half: int = 0
    candidates: int = 0


def is_candidate(entry, people_last_90, today):
    old = (today - features.since(entry)).days > CANDIDATE_AGE_DAYS
    return old and people_last_90 <= CANDIDATE_MAX_PEOPLE


def is_new(entry, today):
    return (today - features.since(entry)).days < NEW_DAYS


def _people_by_feature(found, user_ids):
    people = defaultdict(set)
    for (user_id, key), use in found.items():
        if user_id in user_ids and use.uses:
            people[key].add(user_id)
    return people


def panel(period=DEFAULT_PERIOD, everyone=False, today=None):
    today = today or timezone.localdate()
    period = str(period) if str(period) in PERIODS else DEFAULT_PERIOD
    start, end, length = _window(period, today)
    people = _people(everyone)
    ids = {user.pk for user in people}
    current = usage(start, end, ids)
    before = usage(start - datetime.timedelta(days=length), start - datetime.timedelta(days=1), ids)
    recent = usage(today - datetime.timedelta(days=CANDIDATE_WINDOW_DAYS - 1), today, ids)
    last, _by_user = last_uses(ids)
    in_period = _people_by_feature(current, ids)
    in_recent = _people_by_feature(recent, ids)
    uses, days, previous = Counter(), Counter(), Counter()
    for (_user, key), use in current.items():
        uses[key] += use.uses
        days[key] += use.days
    for (_user, key), use in before.items():
        previous[key] += use.uses

    result = Panel(period=period, total=len(people))
    grouped = defaultdict(list)
    for entry in features.entries():
        key = entry["key"]
        row = FeatureRow(
            entry=entry,
            key=key,
            name=features.name(entry),
            icon=entry["icon"],
            area=entry["area"],
            people=len(in_period[key]),
            total=len(people),
            uses=uses[key],
            days=days[key],
            previous=previous[key],
            last=last.get(key),
            candidate=is_candidate(entry, len(in_recent[key]), today),
            new=is_new(entry, today),
        )
        grouped[entry["area"]].append(row)
        if people and row.people == len(people):
            result.by_all += 1
        if people and row.people * 2 >= len(people) and row.people:
            result.by_half += 1
        result.candidates += row.candidate
    for area in features.AREAS:
        rows = sorted(grouped.get(area, []), key=lambda row: (-row.uses, -row.people, row.name))
        if rows:
            result.areas.append((features.area_name(area), rows))
    known = {entry["key"] for entry in features.entries()}
    retired = {key for (_user, key) in current} | set(last)
    for key in sorted(retired - known):
        result.retired.append(
            FeatureRow(
                entry={},
                key=key,
                name=key,
                icon="history",
                area="",
                people=len(in_period[key]),
                total=len(people),
                uses=uses[key],
                days=days[key],
                last=last.get(key),
                retired=True,
            )
        )
    return result


def candidates_count(today=None):
    """«N candidatas a retirar» for the Administration home."""
    today = today or timezone.localdate()
    ids = {user.pk for user in _people()}
    recent = usage(today - datetime.timedelta(days=CANDIDATE_WINDOW_DAYS - 1), today, ids)
    in_recent = _people_by_feature(recent, ids)
    return sum(
        is_candidate(entry, len(in_recent[entry["key"]]), today) for entry in features.entries()
    )


def weekly(key, today=None, weeks=WEEKS):
    """Uses per week of a feature, oldest first: [(monday, uses)]. Older weeks than the
    detail come from the monthly totals, spread over the days of their month."""
    today = today or timezone.localdate()
    monday = today - datetime.timedelta(days=today.weekday())
    first = monday - datetime.timedelta(weeks=weeks - 1)
    per_day = Counter()
    for day, count in FeatureUsage.objects.filter(feature=key, day__gte=first).values_list(
        "day", "count"
    ):
        per_day[day] += count
    covered = {day.replace(day=1) for day in per_day}
    for month, uses in FeatureUsageMonthly.objects.filter(
        feature=key, month__gte=_month(first)
    ).values_list("month", "uses"):
        if month in covered:
            continue
        following = (month.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        length = (following - month).days
        for offset in range(length):
            per_day[month + datetime.timedelta(days=offset)] += uses / length
    result = []
    for index in range(weeks):
        start = first + datetime.timedelta(weeks=index)
        total = sum(per_day[start + datetime.timedelta(days=d)] for d in range(7))
        result.append((start, round(total)))
    return result


def feature_detail(key, period=DEFAULT_PERIOD, everyone=False, today=None):
    """One feature: weekly chart, who uses it and who never did, and the answers."""
    today = today or timezone.localdate()
    entry = features.get(key)
    start, end, _length = _window(period, today)
    people = _people(everyone)
    ids = {user.pk for user in people}
    current = usage(start, end, ids)
    _last, last_by_user = last_uses(ids)
    users, never = [], []
    for user in people:
        use = current.get((user.pk, key))
        last = last_by_user.get((user.pk, key))
        if use and use.uses:
            users.append({"user": user, "uses": use.uses, "days": use.days, "last": last})
        elif last is None:
            never.append(user)
    users.sort(key=lambda item: (-item["uses"], item["user"].get_display_name()))
    questions = UsageQuestion.objects.filter(feature=key).exclude(answer="")
    counts = Counter(questions.values_list("answer", flat=True))
    answers = [
        {"answer": answer, "label": label, "count": counts.get(answer, 0)}
        for answer, label in UsageQuestion.Answer.choices
        if answer
    ]
    others = list(
        questions.filter(answer=UsageQuestion.Answer.OTHER)
        .select_related("user")
        .order_by("-answered_at")
    )
    chart = weekly(key, today)
    return {
        "entry": entry,
        "key": key,
        "name": features.name(entry) if entry else key,
        "icon": entry["icon"] if entry else "history",
        "users": users,
        "never": never,
        "answers": answers,
        "answered": sum(counts.values()),
        "used_after": questions.filter(used_after__isnull=False).count(),
        "others": others,
        "weeks": chart,
        "weeks_max": max([uses for _week, uses in chart] or [0]) or 1,
        "news_url": news_url(entry) if entry else None,
    }


def user_detail(user, period=DEFAULT_PERIOD, today=None):
    """One person: what they use most, what never, active days and last activity."""
    today = today or timezone.localdate()
    start, end, _length = _window(period, today)
    current = usage(start, end, {user.pk})
    _last, last_by_user = last_uses({user.pk})
    used, never = [], []
    for entry in features.entries():
        key = entry["key"]
        use = current.get((user.pk, key))
        last = last_by_user.get((user.pk, key))
        if use and use.uses:
            used.append(
                {"entry": entry, "name": features.name(entry), "uses": use.uses, "last": last}
            )
        elif last is None:
            never.append({"entry": entry, "name": features.name(entry)})
    used.sort(key=lambda item: (-item["uses"], item["name"]))
    active = FeatureUsage.objects.filter(user=user, day__gte=start, day__lte=end)
    days = active.values("day").distinct().count()  # the detail: the monthly rows add per feature
    last_activity = max(last_by_user.values(), default=None)
    return {"person": user, "used": used, "never": never, "days": days, "last": last_activity}


# ---------------------------------------------------------------------------
# Links of a feature
# ---------------------------------------------------------------------------


def feature_url(entry):
    """Where to try a feature: its news link, else its first view without arguments."""
    url = news_url(entry)
    if url:
        return url
    for view in entry.get("views", ()):
        try:
            return reverse(view)
        except NoReverseMatch:
            continue
    return None


def news_url(entry):
    from phototag import whats_new

    seq = entry.get("whats_new") if entry else None
    for news in whats_new.entries():
        if news["seq"] == seq and news.get("link"):
            return news["link"]["url"]
    return None


def news_entry(entry):
    from phototag import whats_new

    seq = entry.get("whats_new") if entry else None
    for news in whats_new.entries():
        if news["seq"] == seq:
            return whats_new.localized(news)
    return None


# ---------------------------------------------------------------------------
# Asking whoever never used a feature
# ---------------------------------------------------------------------------


def _ever_used(user):
    keys = set(FeatureUsage.objects.filter(user=user).values_list("feature", flat=True))
    keys |= set(FeatureUsageMonthly.objects.filter(user=user).values_list("feature", flat=True))
    return keys


def _active_days_since(user, day):
    detail = FeatureUsage.objects.filter(user=user, day__gte=day).values("day").distinct().count()
    monthly = FeatureUsageMonthly.objects.filter(user=user, month__gte=_month(day)).aggregate(
        most=Max("days")
    )["most"]
    return detail + (monthly or 0)


def question_for(user, now=None):
    """The question to show `user` in Inicio, creating it the first time; or None.

    One a week at most, never the same feature twice, not in a new user's first week and
    not while news or a celebration are waiting (those come first)."""
    from gamification.services import celebrations
    from phototag import whats_new

    if not (settings.USAGE_ASK and settings.USAGE_TRACKING and user.is_player):
        return None
    now = now or timezone.now()
    today = timezone.localdate(now)
    if (now - user.date_joined).days < ASK_NEW_USER_DAYS:
        return None
    if user.whats_new_seen < whats_new.latest_seq() or celebrations.has_pending(user):
        return None
    pending = UsageQuestion.objects.filter(user=user, answer="", used_after__isnull=True).first()
    if pending is not None:
        return pending if features.get(pending.feature) else None
    last = UsageQuestion.objects.filter(user=user).aggregate(last=Max("asked_at"))["last"]
    if last and now - last < datetime.timedelta(days=settings.USAGE_ASK_INTERVAL_DAYS):
        return None
    asked = set(UsageQuestion.objects.filter(user=user).values_list("feature", flat=True))
    used = _ever_used(user)
    cutoff = today - datetime.timedelta(days=settings.USAGE_ASK_AFTER_DAYS)
    options = [
        entry
        for entry in features.entries()
        if entry["ask"]
        and features.since(entry) < cutoff
        and entry["key"] not in used
        and entry["key"] not in asked
    ]
    for entry in sorted(options, key=features.since):
        if _active_days_since(user, features.since(entry)) >= ASK_MIN_ACTIVE_DAYS:
            question, _created = UsageQuestion.objects.get_or_create(
                user=user, feature=entry["key"], defaults={"asked_at": now}
            )
            return question
    return None


def card(question):
    """What the Inicio card shows for a question."""
    entry = features.get(question.feature) or {}
    return {
        "question": question,
        "name": features.name(entry) if entry else question.feature,
        "icon": entry.get("icon", "help"),
        "url": feature_url(entry) if entry else None,
    }


ANSWERS = {
    UsageQuestion.Answer.UNKNOWN,
    UsageQuestion.Answer.NOT_NEEDED,
    UsageQuestion.Answer.CONFUSING,
    UsageQuestion.Answer.OTHER,
    UsageQuestion.Answer.DISMISSED,
}


def answer(user, pk, value, text="", now=None):
    """Save an answer of `user` to their question; returns it (None if not theirs, or if
    it was answered already or the answer is not valid)."""
    if value not in ANSWERS:
        return None
    text = (text or "").strip()[:200] if value == UsageQuestion.Answer.OTHER else ""
    if value == UsageQuestion.Answer.OTHER and not text:
        return None
    updated = UsageQuestion.objects.filter(pk=pk, user=user, answer="").update(
        answer=value, text=text, answered_at=now or timezone.now()
    )
    return UsageQuestion.objects.get(pk=pk) if updated else None


# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------


def fold_old_detail(today=None):
    """Monthly totals of the detail older than USAGE_DETAIL_DAYS, then delete it. Returns
    how many detail rows were folded."""
    today = today or timezone.localdate()
    limit = today - datetime.timedelta(days=settings.USAGE_DETAIL_DAYS)
    old = FeatureUsage.objects.filter(day__lt=limit)
    totals = defaultdict(Use)
    rows = 0
    for user_id, key, day, count, last in old.values_list(
        "user_id", "feature", "day", "count", "last_at"
    ):
        totals[(user_id, key, _month(day))].add(count, 1, last)
        rows += 1
    if not rows:
        return 0
    with transaction.atomic():
        for (user_id, key, month), use in totals.items():
            monthly, created = FeatureUsageMonthly.objects.select_for_update().get_or_create(
                user_id=user_id,
                feature=key,
                month=month,
                defaults={"days": use.days, "uses": use.uses, "last_at": use.last},
            )
            if not created:
                monthly.days += use.days
                monthly.uses += use.uses
                if use.last and (monthly.last_at is None or use.last > monthly.last_at):
                    monthly.last_at = use.last
                monthly.save(update_fields=["days", "uses", "last_at"])
        old.delete()
    logger.info("event=usage_folded rows=%s months=%s", rows, len(totals))
    return rows


def report(days=90, today=None):
    """The panel as text lines, for `manage.py usage_report`."""
    today = today or timezone.localdate()
    period = min(PERIODS, key=lambda key: abs(PERIODS[key] - days))
    result = panel(period, today=today)
    lines = [
        f"Uso de funcionalidades · últimos {PERIODS[period]} días · {result.total} colaboradores",
        f"Usadas por todos: {result.by_all} · por la mitad o más: {result.by_half} · "
        f"candidatas a retirar: {result.candidates}",
    ]
    for area, rows in result.areas:
        lines.append("")
        lines.append(area)
        for row in rows:
            arrow, change = row.trend
            trend = arrow + (f" {change} %" if change else "")
            last = timezone.localtime(row.last).strftime("%Y-%m-%d") if row.last else "—"
            tags = (" [candidata a retirar]" if row.candidate else "") + (
                " [nueva]" if row.new else ""
            )
            lines.append(
                f"  {row.name:<38} {row.people:>2}/{row.total:<2} {row.uses:>6} usos "
                f"{row.days:>4} días {trend:<8} {last}{tags}"
            )
    if result.retired:
        lines += ["", "Retiradas"] + [f"  {row.key}: {row.uses} usos" for row in result.retired]
    return lines
