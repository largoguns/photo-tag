from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.services.users import avatar_ids
from gamification.models import QuizAttempt
from gamification.services import pixelate, quiz, scoring

PERIODS = ("week", "month", "total")


def ranking(request):
    period = request.GET.get("period", "week")
    if period not in PERIODS:
        period = "week"
    from catalog.services import vetoes

    hidden = vetoes.vetoed_user_ids(request.user)  # docs/spec/vetoes.md
    rows = [row for row in scoring.ranking(period) if row[0].pk not in hidden]
    avatars = avatar_ids([user for user, _points, _level in rows])
    entries = [
        {
            "position": index + 1,
            "user": user,
            "points": points,
            "level": level,
            "avatar": avatars.get(user.pk),
            "me": user.pk == request.user.pk,
        }
        for index, (user, points, level) in enumerate(rows)
    ]
    return render(
        request,
        "gamification/ranking.html",
        {
            "period": period,
            "podium": [e for e in entries[:3] if e["points"] > 0],
            "entries": entries,
            "tab_urls": {p: f"{reverse('ranking')}?period={p}" for p in PERIODS},
        },
    )


# ---------------------------------------------------------------------------
# Family quiz (spec section 5.14)
# ---------------------------------------------------------------------------


def quiz_home(request):
    cards = [
        {
            "kind": kind,
            "label": quiz.KIND_LABELS[kind],
            "hint": quiz.KIND_HINTS[kind],
            "icon": quiz.KIND_ICONS[kind],
            "availability": quiz.availability(kind, request.user),
            "scored_left": quiz.scored_left(request.user, kind),
        }
        for kind in quiz.offered_kinds()
    ]
    return render(
        request,
        "gamification/quiz_home.html",
        {
            "cards": cards,
            "is_player": request.user.is_player,
            "daily": quiz.DAILY_SCORED,
            "bonus": quiz.PERFECT_BONUS,
            "timed": quiz.TIMED,
        },
    )


@require_POST
def quiz_start(request):
    try:
        attempt = quiz.start(request.user, request.POST.get("kind", ""))
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect("quiz_home")
    return redirect("quiz_play", pk=attempt.pk)


def _photo(attempt, index, question):
    """How the question's photo is shown: the URL of each level (the view refuses the
    ones whose time has not come), the level allowed now and the reveal pace."""
    if "photo_id" not in attempt.questions[index]:
        return None
    level = quiz.allowed_level(attempt, index)
    if level is None:
        return None
    timed = attempt.kind in quiz.TIMED and level < pixelate.SHARP
    return {
        "url": reverse("quiz_image", args=[attempt.pk, index, level]),
        "template": reverse("quiz_image", args=[attempt.pk, index, 0])[:-2] + "{level}/",
        "level": level,
        "levels": pixelate.SHARP,
        "timed": timed,
        "step": quiz.REVEAL_STEP,
        "elapsed": round(quiz.elapsed(attempt, index), 1),
        # Points if answered now: (until N seconds or None, points).
        "tiers": [*quiz.SPEED_POINTS, (None, 1)],
    }


def _quiz_context(attempt, **extra):
    context = {
        "attempt": attempt,
        "kind_label": quiz.KIND_LABELS[attempt.kind],
        "total": len(attempt.questions),
        "timed": attempt.kind in quiz.TIMED,
    }
    if attempt.is_finished and "question" not in extra:
        points, badges = quiz.result(attempt)
        context.update(points=points, badges=badges, perfect=attempt.correct == context["total"])
    context.update(extra)
    return context


def quiz_play(request, pk):
    """The current question (without its answer) or, once finished, the result."""
    attempt = get_object_or_404(QuizAttempt, pk=pk, user=request.user)
    if attempt.is_finished:
        return render(request, "gamification/quiz_play.html", _quiz_context(attempt))
    request.celebration_waits = True  # never in the middle of a game (celebrations.md)
    attempt = quiz.mark_shown(attempt)
    index = quiz.current_index(attempt)
    question = quiz.public_question(attempt.questions[index])
    return render(
        request,
        "gamification/quiz_play.html",
        _quiz_context(
            attempt,
            question=question,
            number=index + 1,
            photo=_photo(attempt, index, question),
            eyes=_eyes(attempt, index),
        ),
    )


@require_POST
def quiz_answer(request, pk):
    """Answer the current question: the same card comes back showing right and wrong."""
    attempt = get_object_or_404(QuizAttempt, pk=pk, user=request.user)
    request.celebration_waits = True  # the results page shows them, after the game
    # Matching questions send one «match» per face asked about, in order.
    matching = "match" in request.POST
    if "pick_sent" in request.POST:  # choose N people (anecdotes)
        option = request.POST.getlist("pick")
    elif matching:
        option = request.POST.getlist("match")
    else:
        option = request.POST.get("option")
    try:
        attempt, question, chosen, right = quiz.answer(attempt, option)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect("quiz_play", pk=attempt.pk)
    index = len(attempt.answers) - 1
    gained, seconds = quiz.answer_feedback(attempt, index)
    matches = _matches(question, chosen)
    shown = quiz.public_question(question) | {"answer": question["answer"]}
    if matches:
        ok = {match["cover"]["number"]: match["ok"] for match in matches}
        shown["covers"] = [{**c, "ok": ok.get(c["number"])} for c in question["covers"]]
    return render(
        request,
        "gamification/quiz_play.html",
        _quiz_context(
            attempt,
            question=shown,
            number=index + 1,
            chosen=chosen,
            right=right,
            feedback=True,
            gained=gained,
            seconds=seconds,
            photo=_photo(attempt, index, question),
            matches=matches,
            reveal=_reveal(question, video=right and attempt.scored),
            eyes=_eyes(attempt, index, chosen),
        ),
    )


def _reveal(question, video=False):
    """The whole anecdote, once answered (docs/spec/anecdotes.md). With `video` (a right
    answer in the game, never in «Adivinar»), its video as a prize
    (docs/spec/anecdote-videos.md, 3.6)."""
    from catalog.models import Anecdote

    if "anecdote_id" not in question:
        return None
    anecdote = (
        Anecdote.objects.filter(pk=question["anecdote_id"])
        .select_related("told_by", "author", "photo__scan")
        .prefetch_related("protagonists")
        .first()
    )
    if anecdote is None:
        return None
    return {
        "text": anecdote.text,
        "told_by": anecdote.told_by,
        "author": anecdote.author,
        "photo": anecdote.photo if anecdote.photo and anecdote.photo.in_catalog else None,
        "protagonists": list(anecdote.protagonists.all()),
        "anecdote_id": anecdote.pk,
        "video": _anecdote_video(anecdote) if video else None,
    }


def _anecdote_video(anecdote):
    from videos.services import anecdote_jobs

    return anecdote_jobs.current(anecdote)


def _matches(question, chosen):
    """For a matching question: per face asked about, its emoji, the name chosen, the
    right name and whether they agree (in the order of the faces)."""
    if not isinstance(question["answer"], list) or "covers" not in question:
        return None
    asked = [cover for cover in question["covers"] if cover["number"]]
    labels = [option["label"] for option in question["options"]]
    return [
        {
            "cover": cover,
            "chosen": labels[pick],
            "right": labels[answer],
            "ok": pick == answer,
        }
        for cover, pick, answer in zip(asked, chosen, question["answer"], strict=True)
    ]


def quiz_image(request, pk, index, level):
    """The photo of a question at a pixelation level, only for the attempt's owner and
    only once that level's time has come (spec 5.14)."""
    attempt = get_object_or_404(QuizAttempt, pk=pk, user=request.user)
    allowed = quiz.allowed_level(attempt, index)
    if allowed is None or level > pixelate.SHARP:
        raise Http404
    if level > allowed:
        return HttpResponseForbidden()
    from catalog.models import Photo

    photo = get_object_or_404(Photo, pk=attempt.questions[index]["photo_id"])
    from catalog.services import vetoes

    data = pixelate.render(photo, level, vetoes.faces_to_blur(request.user, photo), request.user)
    if data is None:
        raise Http404
    response = HttpResponse(data, content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=300"
    return response


# ---------------------------------------------------------------------------
# Eye games (docs/spec/quiz-eyes.md)
# ---------------------------------------------------------------------------


def _letter(index):
    return "ABCDEFGH"[index]


def _eyes(attempt, index, chosen=None):
    """What an eye question shows: its strips and, once answered (`chosen`), the photo
    opening from the eyes and the caption, or each pair with its names and ages."""
    if attempt.kind not in quiz.EYE_KINDS:
        return None
    question = attempt.questions[index]
    strips = [
        reverse("quiz_eye_strip", args=[attempt.pk, index, number])
        for number in range(len(question.get("crops", [])))
    ]
    eyes = {"strips": strips}
    if question.get("pairs"):
        count = len(question["answer"])
        eyes["young"] = strips[:count]
        eyes["grown"] = [
            {"url": url, "letter": _letter(number)} for number, url in enumerate(strips[count:])
        ]
        if chosen is not None:
            eyes["pairs"] = [
                {
                    "number": number + 1,
                    "young": strips[number],
                    "right": strips[count + right],
                    "right_letter": _letter(right),
                    "chosen_letter": _letter(pick),
                    "ok": pick == right,
                    "name": info["name"],
                    "ages": _pair_ages(info["young"], info["old"]),
                }
                for number, (pick, right, info) in enumerate(
                    zip(chosen, question["answer"], question["reveal"], strict=True)
                )
            ]
        return eyes
    if chosen is not None:
        eyes["photo"] = reverse("quiz_eye_photo", args=[attempt.pk, index])
        eyes.update(_eyes_opening(question))
        eyes["caption"] = _eyes_caption(question.get("reveal") or {})
    return eyes


def _pair_ages(young, old):
    """«6 años → 34 años»."""
    from catalog.services import life_dates

    return f"{life_dates.age_text((young, young))} → {life_dates.age_text((old, old))}"


def _eyes_opening(question):
    """CSS of the photo opening from the strip: the transform and clip that make the
    strip fill the frame at the start of the animation (nothing if the strip is gone)."""
    import math

    from catalog.models import EyeCrop, Photo

    crop = EyeCrop.objects.filter(pk=question.get("eye_crop_id")).first()
    photo = Photo.objects.filter(pk=question.get("photo_id")).only("width", "height").first()
    if crop is None or photo is None or not crop.box or not photo.width or not photo.height:
        return {"ratio": f"{photo.width} / {photo.height}" if photo else ""}
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = crop.box
    center_x, center_y = (x0 + x2) / 2, (y0 + y2) / 2
    width, height = math.hypot(x1 - x0, y1 - y0), math.hypot(x3 - x0, y3 - y0)
    angle = math.degrees(math.atan2(y1 - y0, x1 - x0))
    scale = photo.width / width
    shown = min(1.0, height * scale / photo.height)
    inset = (1 - shown) / 2 * 100
    move_x = 50 - center_x / photo.width * 100
    move_y = 50 - center_y / photo.height * 100
    return {
        "ratio": f"{photo.width} / {photo.height}",
        "from": (
            f"scale({scale:.3f}) rotate({-angle:.2f}deg) translate({move_x:.2f}%, {move_y:.2f}%)"
        ),
        "clip": f"inset({inset:.2f}% 0 {inset:.2f}% 0)",
    }


def _eyes_caption(reveal):
    """«María · Tenía 7 años · 1985» (or «Década de 1980»)."""
    from django.utils.translation import gettext as _

    from catalog.services import life_dates

    parts = [reveal.get("name", "")]
    if reveal.get("ages"):
        parts.append(life_dates.age_caption(tuple(reveal["ages"])))
    when = reveal.get("when")
    if when:
        parts.append(
            _("Década de %(decade)s") % {"decade": when["year"]}
            if when["decade"]
            else str(when["year"])
        )
    return " · ".join(part for part in parts if part)


def quiz_eye_strip(request, pk, index, number):
    """Strip `number` of an eye question: never by face or photo id (that would give the
    answer away), only to the attempt's owner and once the question is reached."""
    attempt = get_object_or_404(QuizAttempt, pk=pk, user=request.user)
    if not quiz.eye_strip_allowed(attempt, index, number):
        raise Http404
    from catalog.models import EyeCrop
    from scanner.services import eye_crops

    crop = get_object_or_404(EyeCrop, pk=attempt.questions[index]["crops"][number])
    try:
        path = eye_crops.strip_path(crop.image_key)
    except ValueError as exc:
        raise Http404 from exc
    if not path.exists():
        raise Http404
    response = FileResponse(path.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=300"
    return response


def quiz_eye_photo(request, pk, index):
    """The whole photo of an eye question: 403 until it has been answered."""
    attempt = get_object_or_404(QuizAttempt, pk=pk, user=request.user)
    if not 0 <= index < len(attempt.questions):
        raise Http404
    if not quiz.eye_photo_allowed(attempt, index):
        return HttpResponseForbidden()
    from catalog.models import Photo
    from catalog.services import vetoes

    photo = get_object_or_404(Photo, pk=attempt.questions[index]["photo_id"])
    data = pixelate.render(
        photo, pixelate.SHARP, vetoes.faces_to_blur(request.user, photo), request.user
    )
    if data is None:
        raise Http404
    response = HttpResponse(data, content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=300"
    return response
