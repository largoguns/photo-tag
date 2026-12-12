"""Grouped push notifications (spec section 5.9).

No event queue: each pass counts what happened since the last notification of each
kind, sends at most one notification per kind and interval, and stays quiet at night.
"""

import datetime
import logging
from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext, ngettext

from catalog.models import Photo, Proposal
from catalog.services.voting import pending_for_user
from notifications.models import NotificationSettings, PushSubscription
from notifications.services import payloads, push

logger = logging.getLogger("notifications")


@dataclass
class Digest:
    kind: str  # new_photos, pending_votes, resolved, challenge, reviews, questions, answers
    counts: dict

    @property
    def tag(self):
        return f"phototag-{self.kind}"

    def url(self):
        if self.kind == "birthdays":
            return self.counts["url"]
        if self.kind == "stories":
            return reverse("photo_detail", args=[self.counts["photo"]]) + "#stories"
        if self.kind == "questions":
            return reverse("questions")
        if self.kind == "anecdotes":
            return reverse("quiz_home")
        if self.kind == "videos":
            if self.counts["videos"] == 1:
                return reverse("video_detail", args=[self.counts["video"]])
            return reverse("video_list")
        if self.kind == "answers":
            return reverse("questions") + "?box=mine"
        if self.kind == "reviews":
            return reverse("admin_event_types" if self.counts["events"] else "admin_locations")
        if self.kind == "challenge":
            return {
                "overtaken": reverse("ranking"),
                "votes": reverse("gallery") + "?mine=1",
            }.get(self.counts["variant"], reverse("next_uncataloged"))
        if self.kind == "new_photos":
            return reverse("next_uncataloged")
        if self.kind == "pending_votes":
            return reverse("gallery") + "?mine=1"
        return reverse("home")

    def body(self):
        """Generic text in the active language; never includes people's names (but who
        told the new stories, and whose birthday it is)."""
        if self.kind == "birthdays":
            return birthday_body(self.counts["people"])
        if self.kind == "challenge":
            return challenge_body(self.counts)
        if self.kind == "videos":
            if self.counts["videos"] == 1:
                return gettext("Ya puedes verlo en PhotoTag.")
            return gettext("El más reciente: %(title)s") % {"title": self.counts["title"]}
        if self.kind == "anecdotes":
            # Never who is in them: guessing that is the game (docs/spec/anecdotes.md).
            n = self.counts["anecdotes"]
            return ngettext(
                "Hay %(count)s anécdota nueva para adivinar",
                "Hay %(count)s anécdotas nuevas para adivinar",
                n,
            ) % {"count": n}
        if self.kind == "stories":
            n = self.counts["stories"]
            # Who told them, when it is one person (docs/spec/voice-stories.md).
            if self.counts.get("teller"):
                return ngettext(
                    "%(name)s ha contado %(count)s historia nueva",
                    "%(name)s ha contado %(count)s historias nuevas",
                    n,
                ) % {"name": self.counts["teller"], "count": n}
            return ngettext(
                "%(count)s historia nueva sobre las fotos",
                "%(count)s historias nuevas sobre las fotos",
                n,
            ) % {"count": n}
        if self.kind == "questions":
            n = self.counts["questions"]
            return ngettext(
                "%(count)s pregunta nueva para ti sobre las fotos",
                "%(count)s preguntas nuevas para ti sobre las fotos",
                n,
            ) % {"count": n}
        if self.kind == "answers":
            n = self.counts["answers"]
            return ngettext(
                "%(count)s respuesta nueva a tus preguntas",
                "%(count)s respuestas nuevas a tus preguntas",
                n,
            ) % {"count": n}
        if self.kind == "reviews":
            n = self.counts["events"] + self.counts["locations"]
            return ngettext(
                "%(count)s evento o lugar nuevo para revisar",
                "%(count)s eventos o lugares nuevos para revisar",
                n,
            ) % {"count": n}
        if self.kind == "new_photos":
            n = self.counts["photos"]  # how many (photos_ids: the newest, for the image)
            return ngettext(
                "%(count)s foto nueva para catalogar",
                "%(count)s fotos nuevas para catalogar",
                n,
            ) % {"count": n}
        if self.kind == "pending_votes":
            n = self.counts["proposals"]
            return ngettext(
                "%(count)s propuesta espera tu voto",
                "%(count)s propuestas esperan tu voto",
                n,
            ) % {"count": n}
        parts = []
        if self.counts["accepted"]:
            n = self.counts["accepted"]
            parts.append(
                ngettext(
                    "%(count)s propuesta tuya aceptada",
                    "%(count)s propuestas tuyas aceptadas",
                    n,
                )
                % {"count": n}
            )
        if self.counts["rejected"]:
            n = self.counts["rejected"]
            parts.append(
                ngettext(
                    "%(count)s propuesta tuya rechazada",
                    "%(count)s propuestas tuyas rechazadas",
                    n,
                )
                % {"count": n}
            )
        if self.counts.get("cancelled"):
            n = self.counts["cancelled"]
            parts.append(
                ngettext(
                    "%(count)s propuesta tuya anulada: se eliminó la persona",
                    "%(count)s propuestas tuyas anuladas: se eliminó la persona",
                    n,
                )
                % {"count": n}
            )
        return " · ".join(parts)

    @property
    def payload_kind(self):
        """Kind for the icon and emoji: birthdays of those who are gone have their own."""
        if self.kind == "birthdays" and all(gone for _pk, _age, gone in self.counts["people"]):
            return "memorial"
        return self.kind

    def heading(self):
        """A title of its own («Nuevo vídeo: Navidades»), or None for the kind's one."""
        if self.kind == "videos":
            n = self.counts["videos"]
            if n == 1:
                return gettext("Nuevo vídeo: %(title)s") % {"title": self.counts["title"]}
            return ngettext("%(count)s vídeo nuevo", "%(count)s vídeos nuevos", n) % {"count": n}
        return None

    def actions(self):
        """Up to two buttons (Android and desktop): each opens its own page."""
        from notifications.services.payloads import action

        kind = self.kind
        if kind == "videos":
            if self.counts["videos"] == 1:
                return [action("video", gettext("Ver vídeo"), self.url())]
            return [action("videos", gettext("Ver vídeos"), self.url())]
        if kind == "birthdays":
            buttons = []
            people = self.counts["people"]
            if self.counts.get("video_url"):
                label = (
                    gettext("Ver su vídeo de recuerdo") if people[0][2] else gettext("Ver su vídeo")
                )
                buttons.append(action("video", label, self.counts["video_url"]))
            if len(people) == 1:
                photos = reverse("gallery") + f"?person={people[0][0]}"
                buttons.append(action("photos", gettext("Ver sus fotos"), photos))
            return buttons
        labels = {
            "questions": ("answer", gettext("Responder")),
            "answers": ("answers", gettext("Ver respuesta")),
            "stories": ("listen", gettext("Escuchar")),
            "anecdotes": ("guess", gettext("Adivinar")),
            "new_photos": ("catalog", gettext("Catalogar")),
            "pending_votes": ("vote", gettext("Votar")),
            "reviews": ("review", gettext("Revisar")),
        }
        if kind in labels:
            name, label = labels[kind]
            return [action(name, label, self.url())]
        if kind == "challenge":
            return [
                action("quiz", gettext("Jugar al quiz"), reverse("quiz_home")),
                action("vote", gettext("Votar"), reverse("gallery") + "?mine=1"),
            ]
        return []

    def image(self, user):
        """URL of the notification's image (signed, for `user`), or None."""
        from notifications.services import images

        counts = self.counts
        if self.kind == "videos":
            return images.url_for(images.VIDEO, [counts["video"]], user)
        if self.kind == "birthdays":
            people = counts["people"]
            gone = all(dead for _pk, _age, dead in people)
            return images.url_for(images.FACES, [pk for pk, _age, _dead in people], user, gone)
        if self.kind in ("questions", "answers", "new_photos", "stories"):
            ids = counts.get("photos_ids") or counts.get("photos") or []
            if self.kind == "stories":
                ids = [counts["photo"]] if counts.get("photo") else []
            if not isinstance(ids, list):
                ids = []
            return images.url_for(images.PHOTOS, ids, user)
        return None  # anecdotes, challenges, votes and reviews never show faces

    def payload(self, image=None):
        from notifications.services import payloads

        return payloads.build(
            self.payload_kind,
            self.body(),
            self.url(),
            self.tag,
            actions=self.actions(),
            image=image,
            heading=self.heading(),
        )


def challenge_body(counts):
    from gamification.services.levels import level_for

    if counts["variant"] == "overtaken":
        return ngettext(
            "Te han adelantado en el ranking de la semana: "
            "estás a %(gap)s punto del puesto %(place)s.",
            "Te han adelantado en el ranking de la semana: "
            "estás a %(gap)s puntos del puesto %(place)s.",
            counts["gap"],
        ) % {"gap": counts["gap"], "place": counts["place"]}
    level = level_for(counts["points"])
    if level.next_name:
        goal = gettext("Te faltan %(missing)s puntos para %(next)s") % {
            "missing": level.missing,
            "next": level.next_name,
        }
    else:
        goal = gettext("Sigue cuidando el álbum")
    if counts["variant"] == "votes":
        task = ngettext(
            "hay %(count)s propuesta esperando tu voto",
            "hay %(count)s propuestas esperando tu voto",
            counts["count"],
        )
    else:
        task = ngettext(
            "hay %(count)s foto por catalogar",
            "hay %(count)s fotos por catalogar",
            counts["count"],
        )
    return f"{goal}: {task % {'count': counts['count']}}."


def challenge_for(user, now):
    """The most motivating challenge for an idle collaborator, or None."""
    from accounts.models import AuditLog
    from gamification.services import scoring

    if not user.is_player:
        return None
    recent = now - datetime.timedelta(days=2)
    if AuditLog.objects.filter(
        user=user, action__in=["proposal.create", "vote.cast"], created_at__gte=recent
    ).exists():
        return None  # already playing: no need to nudge
    rows = scoring.ranking("week")
    position = next((i for i, row in enumerate(rows) if row[0].pk == user.pk), None)
    if position:  # someone is ahead this week
        mine, ahead = rows[position][1], rows[position - 1][1]
        if ahead > mine:
            return {"variant": "overtaken", "gap": ahead - mine, "place": position}
    points = scoring.total(user)
    votes = pending_for_user(user).exclude(author=user).count()
    if votes:
        return {"variant": "votes", "count": votes, "points": points}
    photos = Photo.objects.visible().exclude(status=Photo.Status.CATALOGED).count()
    if photos:
        return {"variant": "photos", "count": photos, "points": points}
    return None


def parse_quiet_hours(value):
    """'22-9' → (22, 9). Empty or invalid disables quiet hours."""
    try:
        start, end = (int(part) for part in str(value).split("-"))
    except ValueError:
        return None
    if not (0 <= start <= 23 and 0 <= end <= 23) or start == end:
        return None
    return start, end


def in_quiet_hours(now, quiet=None):
    quiet = parse_quiet_hours(settings.NOTIFY_QUIET_HOURS if quiet is None else quiet)
    if quiet is None:
        return False
    start, end = quiet
    hour = timezone.localtime(now).hour
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end  # crosses midnight, e.g. 22-9


def collect(user, prefs, now=None):
    """Digests with something new since the last notification of each kind."""
    digests = []
    if prefs.challenges:
        challenge = challenge_for(user, now or timezone.now())
        if challenge:
            digests.append(Digest("challenge", challenge))
    if user.is_catalog_admin and prefs.reviews:
        waiting = Proposal.objects.filter(
            status=Proposal.Status.OPEN, created_at__gt=prefs.reviews_sent_at
        )
        events = waiting.filter(kind=Proposal.Kind.EVENT, event_type__is_provisional=True).count()
        places = waiting.filter(kind=Proposal.Kind.LOCATION, location__is_provisional=True).count()
        if events or places:
            digests.append(Digest("reviews", {"events": events, "locations": places}))
    if prefs.questions:
        from catalog.services import questions

        asked = questions.new_for(user, prefs.questions_sent_at)
        if asked:
            photos = questions.new_photo_ids(user, prefs.questions_sent_at)
            digests.append(Digest("questions", {"questions": asked, "photos": photos}))
        answered = questions.answers_for(user, prefs.answers_sent_at)
        if answered:
            photos = questions.answer_photo_ids(user, prefs.answers_sent_at)
            digests.append(Digest("answers", {"answers": answered, "photos": photos}))
    if prefs.stories:
        found = stories_for(user, prefs.stories_sent_at)
        if found:
            digests.append(Digest("stories", found))
    if prefs.anecdotes:
        from catalog.services import anecdotes

        new = anecdotes.playable_for(user).filter(created_at__gt=prefs.anecdotes_sent_at)
        count = new.values("pk").distinct().count()
        if count:
            digests.append(Digest("anecdotes", {"anecdotes": count}))
    if prefs.new_videos:
        found = videos_for(user, prefs.new_videos_sent_at)
        if found:
            digests.append(Digest("videos", found))
    if prefs.new_photos:
        new = Photo.objects.visible().filter(created_at__gt=prefs.new_photos_sent_at)
        count = new.count()
        if count:
            ids = list(new.order_by("-created_at", "-pk").values_list("pk", flat=True)[:3])
            digests.append(Digest("new_photos", {"photos": count, "photos_ids": ids}))
    if prefs.pending_votes:
        proposals = (
            pending_for_user(user)
            .filter(created_at__gt=prefs.pending_votes_sent_at)
            .exclude(author=user)
            .count()
        )
        if proposals:
            digests.append(Digest("pending_votes", {"proposals": proposals}))
    if prefs.resolved:
        decided = Proposal.objects.filter(author=user, decided_at__gt=prefs.resolved_sent_at)
        accepted = decided.filter(status=Proposal.Status.ACCEPTED).count()
        rejected = decided.filter(status=Proposal.Status.REJECTED).count()
        # Cancelled because their person was deleted (docs/spec/delete-persons.md).
        # Not the ones they withdrew themselves (suggestions-faces-withdraw-compare.md, 2.2).
        cancelled = (
            decided.filter(status=Proposal.Status.CANCELLED).exclude(decided_by=user).count()
        )
        if accepted or rejected or cancelled:
            digests.append(
                Digest(
                    "resolved",
                    {"accepted": accepted, "rejected": rejected, "cancelled": cancelled},
                )
            )
    return digests


def birthday_body(people):
    """«Hoy es el cumpleaños de la abuela Carmen: 85 años 🎂», «Hoy Carmen habría cumplido
    90 años», or both names when there are several."""
    from catalog.models import Person

    persons = {p.pk: p for p in Person.objects.filter(pk__in=[pk for pk, _a, _d in people])}
    if len(people) == 1:
        pk, age, gone = people[0]
        name = persons[pk].shown_name
        if gone:
            return gettext("Hoy %(name)s habría cumplido %(age)s años") % {"name": name, "age": age}
        return gettext("Hoy es el cumpleaños de %(name)s: %(age)s años 🎂") % {
            "name": name,
            "age": age,
        }
    names = [persons[pk].shown_name for pk, _a, _d in people if pk in persons]
    listed = gettext("%(names)s y %(last)s") % {"names": ", ".join(names[:-1]), "last": names[-1]}
    return gettext("Hoy es el cumpleaños de %(names)s 🎂") % {"names": listed}


def birthdays_for(user, prefs, today):
    """Today's birthdays for `user`: never their own (Soy yo), nor persons they vetoed;
    those who are gone and pets only with their preferences."""
    from catalog.services import life_dates, vetoes
    from videos.services import birthdays as birthday_videos

    if not prefs.birthdays and not prefs.birthdays_deceased:
        return None
    own = list(user.__class__.objects.filter(pk=user.pk).values_list("person", flat=True))
    exclude = {pk for pk in own if pk} | set(vetoes.vetoed_ids(user))
    found = life_dates.birthdays_on(
        today, deceased=prefs.birthdays_deceased, pets=prefs.birthdays_pets, exclude=exclude
    )
    if not prefs.birthdays:  # only the ones who are gone
        found = [p for p in found if p.death_date]
    if not found:
        return None
    people = [(p.pk, life_dates.age_on(p, today), bool(p.death_date)) for p in found]
    url = reverse("home") + "#birthdays"
    video_url = None
    if len(found) == 1:
        video = birthday_videos.video_for(found[0], today)
        video_url = reverse("video_detail", args=[video.pk]) if video else None
        url = video_url or reverse("person_detail", args=[found[0].pk])
    return {"people": people, "url": url, "video_url": video_url}


def send_birthdays(now=None):
    """Worker job: the birthday notification of the day, once, after the quiet hours."""
    if not push.is_enabled():
        return 0
    now = now or timezone.now()
    if in_quiet_hours(now):
        return 0
    today = timezone.localdate(now)
    sent = 0
    users = (
        get_user_model()
        .objects.filter(is_active=True, must_change_password=False)
        .filter(push_subscriptions__isnull=False)
        .distinct()
    )
    for user in users:
        prefs = NotificationSettings.for_user(user)
        if prefs.birthdays_sent_on == today:
            continue
        found = birthdays_for(user, prefs, today)
        prefs.birthdays_sent_on = today
        prefs.save(update_fields=["birthdays_sent_on"])
        if found and deliver(user, Digest("birthdays", found), prefs):
            sent += 1
    return sent


def stories_for(user, since):
    """Stories ready since `since` told by others: how many, the first photo and who told
    them when it is a single person (not one `user` vetoed)."""
    from catalog.models import PhotoStory
    from catalog.services import stories, vetoes

    found = list(
        PhotoStory.objects.filter(status=PhotoStory.Status.READY, ready_at__gt=since)
        .exclude(author=user)
        .select_related("author", "told_by")
        .order_by("ready_at", "pk")
    )
    if not found:
        return None
    vetoed = vetoes.vetoed_ids(user)
    tellers = {(s.told_by_id and f"p{s.told_by_id}") or f"u{s.author_id}" for s in found}
    teller = ""
    if len(tellers) == 1 and found[0].told_by_id not in vetoed:
        teller = stories.teller_name(found[0])
    return {"stories": len(found), "photo": found[0].photo_id, "teller": teller}


def deliver(user, digest, prefs=None):
    """Send one digest to every device of the user, each in its own language; with an
    image unless the user turned images off («Mostrar imágenes en los avisos»)."""
    prefs = prefs or NotificationSettings.for_user(user)
    image = None
    if prefs.images:
        try:
            image = digest.image(user)
        except Exception:  # never without the notification
            logger.exception("event=notify_image_failed kind=%s", digest.kind)
    delivered = False
    for subscription in list(PushSubscription.objects.filter(user=user)):
        with translation.override(subscription.language):
            payload = digest.payload(image)
        delivered = push.send(subscription, payload) or delivered
    return delivered


def videos_for(user, since):
    """Videos finished since `since` that `user` may see: automatic ones and manual ones
    by others, never birthday videos (the birthday notification has them)."""
    from django.db.models import Q

    from videos.models import VideoJob
    from videos.services import listing

    found = (
        listing._visible(user)
        .filter(status=VideoJob.Status.DONE, finished_at__gt=since)
        .filter(Q(origin=VideoJob.Origin.AUTO) | ~Q(requested_by=user))
        .exclude(options__birthday__has_key="year")
        .order_by("-finished_at", "-pk")
    )
    count = found.count()
    if not count:
        return None
    latest = found.first()
    return {"videos": count, "video": latest.pk, "title": latest.title}


def send_digests(now=None):
    """Worker job. Returns how many notifications were delivered."""
    if not push.is_enabled():
        return 0
    now = now or timezone.now()
    if in_quiet_hours(now):
        return 0
    interval = datetime.timedelta(minutes=settings.NOTIFY_MIN_INTERVAL_MINUTES)
    challenge_interval = datetime.timedelta(days=settings.NOTIFY_CHALLENGE_DAYS)
    users = (
        get_user_model()
        .objects.filter(is_active=True, must_change_password=False)
        .filter(push_subscriptions__isnull=False)
        .distinct()
    )
    sent = 0
    for user in users:
        prefs = NotificationSettings.for_user(user)
        for digest in collect(user, prefs, now):
            field = f"{digest.kind}_sent_at"
            wait = challenge_interval if digest.kind == "challenge" else interval
            if now - getattr(prefs, field) < wait:
                continue
            if deliver(user, digest, prefs):
                setattr(prefs, field, now)
                prefs.save(update_fields=[field])
                sent += 1
    if sent:
        logger.info("event=digests_sent count=%d", sent)
    return sent


def send_test(user):
    """Immediate notification to check that a user's devices receive pushes."""
    delivered = 0
    for subscription in list(PushSubscription.objects.filter(user=user)):
        with translation.override(subscription.language):
            payload = payloads.build(
                "test",
                gettext("Los avisos funcionan en este dispositivo."),
                reverse("home"),
                "phototag-test",
            )
        delivered += push.send(subscription, payload)
    return delivered
