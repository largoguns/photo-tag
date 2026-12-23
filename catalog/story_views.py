"""Voice stories of a photo: tell, listen, edit and delete (docs/spec/voice-stories.md).

The rules live in catalog/services/stories.py. Every response that changes the stories
answers, with HTMX or fetch, the stories section of the photo; without JavaScript it goes
back to the photo.
"""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from catalog.models import Person, Photo, PhotoStory
from catalog.services import stories, story_storage
from videos.http import ranged_file_response


def _wants_fragment(request):
    return request.htmx_partial or request.headers.get("X-Requested-With") == "fetch"


def _story(pk):
    """A story anyone may ask for: the drafts of a visit only exist in its review."""
    stories_ = PhotoStory.objects.exclude(status=PhotoStory.Status.DRAFT)
    return get_object_or_404(stories_.select_related("photo"), pk=pk)


def section(request, photo, status=200, error=""):
    """The «Historias» section of a photo (also polled while one is being processed)."""
    return render(
        request,
        "catalog/_stories_section.html",
        {
            "photo": photo,
            "stories": stories.for_photo(photo, request.user),
            "story_error": error,
            "in_view": request.GET.get("in") == "view",
        },
        status=status,
    )


def _back(request, photo, error=""):
    if _wants_fragment(request):
        return section(request, photo, status=400 if error else 200, error=error)
    if error:
        messages.error(request, error)
    return redirect(f"{reverse('photo_detail', args=[photo.pk])}#stories")


def story_section(request, pk):
    return section(request, get_object_or_404(Photo, pk=pk))


@require_POST
def story_create(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    told_by = None
    if request.POST.get("teller") == "person":
        told_by_id = request.POST.get("told_by_id", "")
        told_by = (
            Person.objects.active().filter(pk=told_by_id).first() if told_by_id.isdigit() else None
        )
        if told_by is None:
            return _back(request, photo, _("Elige quién la cuenta."))
    try:
        stories.create(
            request.user,
            photo,
            audio=request.FILES.get("audio"),
            text=request.POST.get("text", ""),
            # Without the field (a client that does not send it): the photo's people.
            person_ids=request.POST.getlist("persons") if "persons_sent" in request.POST else None,
            told_by=told_by,
        )
    except ValidationError as exc:
        return _back(request, photo, " ".join(exc.messages))
    if not _wants_fragment(request):
        messages.success(request, _("Historia guardada."))
    return _back(request, photo)


@require_POST
def story_edit(request, pk):
    story = _story(pk)
    try:
        stories.edit(
            request.user,
            story,
            text=request.POST.get("text", ""),
            person_ids=request.POST.getlist("persons"),
        )
    except ValidationError as exc:
        return _back(request, story.photo, " ".join(exc.messages))
    return _back(request, story.photo)


@require_POST
def story_delete(request, pk):
    story = _story(pk)
    photo = story.photo
    stories.delete(request.user, story)  # PermissionDenied → 403
    if not _wants_fragment(request):
        messages.success(request, _("Historia borrada."))
    return _back(request, photo)


@require_POST
def story_retry(request, pk):
    story = _story(pk)
    stories.retry(request.user, story)
    return _back(request, story.photo)


def story_audio(request, pk):
    """The processed audio, only with a session (every view requires one) and by ranges."""
    story = get_object_or_404(PhotoStory, pk=pk, status=PhotoStory.Status.READY)
    if not story.audio_key:
        raise Http404
    path = story_storage.path(story.audio_key)
    if not path.exists():
        raise Http404
    return ranged_file_response(request, path, "audio/mp4")
