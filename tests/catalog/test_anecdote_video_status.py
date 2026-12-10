"""«Generando el vídeo… N %» refreshes on its own (docs/spec/anecdote-videos.md, 4.3 and
5): the anecdote's page and its card of «En preparación» ask every few seconds while
there is a job, and reload once it is over."""

import pytest
from django.urls import reverse
from django.utils import translation

from accounts.models import Role
from catalog.models import Anecdote, Person
from tests.conftest import make_user
from videos.models import VideoJob

pytestmark = pytest.mark.django_db

TEXT = "Aly se comió la empanada entera. Luego Aly dijo que había sido el perro del vecino."


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def author():
    return make_user("autora")


@pytest.fixture
def anecdote(author):
    anecdote = Anecdote.objects.create(
        author=author,
        text=TEXT,
        narration_key="stories/voice.m4a",
        narration_seconds=6.0,
        narration_status=Anecdote.NarrationStatus.READY,
        narration_words=[{"w": "aly", "s": 0.3, "e": 0.6}],
    )
    anecdote.protagonists.set([Person.objects.create(display_name="Aly Gómez")])
    return anecdote


def running(anecdote, progress=40):
    return VideoJob.objects.create(
        source_type=VideoJob.SourceType.ANECDOTE,
        style=VideoJob.Style.ANECDOTE,
        anecdote=anecdote,
        status=VideoJob.Status.RUNNING,
        progress=progress,
    )


def test_the_page_and_the_card_poll_only_while_there_is_a_job(client, author, anecdote):
    status = reverse("anecdote_video_status", args=[anecdote.pk])
    client.force_login(author)
    page = client.get(reverse("anecdote_detail", args=[anecdote.pk])).content.decode()
    assert status not in page
    running(anecdote)
    page = client.get(reverse("anecdote_detail", args=[anecdote.pk])).content.decode()
    assert f'hx-get="{status}"' in page and "Generando el vídeo… 40 %" in page
    strip = client.get(reverse("anecdote_list")).content.decode()
    assert f'hx-get="{status}?part=prep"' in strip


def test_the_progress_comes_back_and_the_end_reloads(client, author, anecdote):
    job = running(anecdote)
    status = reverse("anecdote_video_status", args=[anecdote.pk])
    client.force_login(author)
    VideoJob.objects.filter(pk=job.pk).update(progress=75)
    body = client.get(status).content.decode()
    assert "Generando el vídeo… 75 %" in body and "every 3s" in body
    card = client.get(status + "?part=prep").content.decode()
    assert "Generando… 75 %" in card and "anecdote-prep-card" in card
    VideoJob.objects.filter(pk=job.pk).update(status=VideoJob.Status.DONE, progress=100)
    response = client.get(status)
    assert response.status_code == 204 and response["HX-Refresh"] == "true"


def test_only_the_author_and_administrators(client, author, anecdote):
    running(anecdote)
    status = reverse("anecdote_video_status", args=[anecdote.pk])
    client.force_login(make_user("bruno"))
    assert client.get(status).status_code == 403
    client.force_login(make_user("admin", role=Role.ADMIN))
    assert client.get(status).status_code == 200
