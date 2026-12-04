"""Voice stories about the photos (docs/spec/voice-stories.md)."""

import json
import shutil
import subprocess

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone, translation

from accounts.models import AuditLog
from catalog.models import Face, FileCleanup, Person, Photo, PhotoStory
from catalog.services import persons as person_service
from catalog.services import stories, story_storage
from gamification.models import ScoreEvent
from gamification.services import achievements

pytestmark = pytest.mark.django_db

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def carmen(photo):
    """Carmen is in the photo (accepted face)."""
    person = Person.objects.create(display_name="Carmen")
    Face.objects.filter(pk=photo.faces.order_by("x").first().pk).update(person=person)
    return person


def audio_file(name="story.webm", data=b"\x1aE\xdf\xa3 fake webm", content_type="audio/webm"):
    return SimpleUploadedFile(name, data, content_type=content_type)


def tone(path, seconds=3.0, silence=1.0):
    """A sine tone between two silences (what the worker trims)."""
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={silence}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={silence}",
            "-filter_complex", "[0][1][2]concat=n=3:v=0:a=1",
            "-c:a", "libopus" if str(path).endswith(".webm") else "pcm_s16le",
            str(path),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return path


def create(client, photo, **data):
    return client.post(
        reverse("story_create", args=[photo.pk]), data, HTTP_X_REQUESTED_WITH="fetch"
    )


# --- Telling --------------------------------------------------------------------------


def test_an_audio_is_received_and_waits_for_the_worker(client, photo, carmen, alice):
    client.force_login(alice)

    response = create(client, photo, audio=audio_file(), text="La Feria", teller="me")

    assert response.status_code == 200 and 'id="stories"' in response.content.decode()
    story = PhotoStory.objects.get()
    assert story.status == PhotoStory.Status.PROCESSING and story.author == alice
    assert story_storage.incoming_path(story.incoming_name).exists()
    assert list(story.persons.all()) == [carmen]  # the photo's people by default
    assert AuditLog.objects.filter(action="story.create").exists()
    # The author sees it being prepared; the rest only once ready.
    assert "Preparando el audio" in response.content.decode()


def test_limits_and_session(client, photo, alice, settings):
    response = client.post(reverse("story_create", args=[photo.pk]), {"text": "Hola"})
    assert response.status_code == 302 and "login" in response["Location"]

    client.force_login(alice)
    settings.STORY_MAX_UPLOAD_MB = 0
    response = create(client, photo, audio=audio_file())
    assert response.status_code == 400 and "demasiado grande" in response.content.decode()
    settings.STORY_MAX_UPLOAD_MB = 30
    response = create(client, photo, audio=audio_file("x.pdf", b"%PDF", "application/pdf"))
    assert response.status_code == 400 and "no es un audio" in response.content.decode()
    assert create(client, photo).status_code == 400  # nothing told
    assert create(client, photo, audio=audio_file(), text="x" * 501).status_code == 400
    assert not PhotoStory.objects.exists()


def test_a_written_story_is_ready_at_once(client, photo, carmen, alice):
    client.force_login(alice)

    create(client, photo, text="Ese día se nos rompió el coche volviendo de la Feria.")

    story = PhotoStory.objects.get()
    assert story.status == PhotoStory.Status.READY and story.ready_at and not story.has_audio
    content = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    assert "se nos rompió el coche" in content


def test_told_by_someone_else(client, photo, carmen, alice):
    client.force_login(alice)

    create(client, photo, text="La boda.", teller="person", told_by_id=carmen.pk)

    story = PhotoStory.objects.get()
    assert story.told_by == carmen
    section = client.get(reverse("story_section", args=[photo.pk])).content.decode()
    assert "Contada por Carmen" in section and f"grabada por {alice.get_display_name()}" in section
    assert create(client, photo, text="x", teller="person").status_code == 400  # nobody chosen


def test_mentions_can_be_chosen_and_show_on_the_person(client, photo, carmen, alice):
    luis = Person.objects.create(display_name="Luis")
    client.force_login(alice)

    create(client, photo, text="Con Luis.", persons=[luis.pk], persons_sent="1")

    assert list(PhotoStory.objects.get().persons.all()) == [luis]
    page = client.get(reverse("person_detail", args=[luis.pk])).content.decode()
    assert "Con Luis." in page and "person-stories" in page
    assert (
        "Con Luis." not in client.get(reverse("person_detail", args=[carmen.pk])).content.decode()
    )


# --- Processing ------------------------------------------------------------------------


@needs_ffmpeg
def test_the_worker_converts_trims_and_cleans_up(client, photo, alice, tmp_path):
    client.force_login(alice)
    source = tone(tmp_path / "story.wav")
    upload = SimpleUploadedFile("story.wav", source.read_bytes(), content_type="audio/wav")
    create(client, photo, audio=upload)
    story = PhotoStory.objects.get()
    incoming = story_storage.incoming_path(story.incoming_name)

    assert stories.process_pending() == 1

    story.refresh_from_db()
    assert story.status == PhotoStory.Status.READY and not story.incoming_name and story.ready_at
    assert not incoming.exists()
    audio = story_storage.path(story.audio_key)
    probe = json.loads(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(audio)],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
    )
    stream = probe["streams"][0]
    assert stream["codec_name"] == "aac" and stream["channels"] == 1
    assert 2.0 < float(probe["format"]["duration"]) < 4.0  # the silences are gone
    assert story.duration_seconds == pytest.approx(float(probe["format"]["duration"]), abs=0.2)


@needs_ffmpeg
def test_a_broken_file_fails_and_can_be_retried(client, photo, alice):
    client.force_login(alice)
    create(client, photo, audio=audio_file(data=b"not audio at all"))
    story = PhotoStory.objects.get()

    assert stories.process_pending() == 0

    story.refresh_from_db()
    assert story.status == PhotoStory.Status.FAILED and story.error
    assert story_storage.incoming_path(story.incoming_name).exists()  # kept for a retry
    client.post(reverse("story_retry", args=[story.pk]), HTTP_X_REQUESTED_WITH="fetch")
    story.refresh_from_db()
    assert story.status == PhotoStory.Status.PROCESSING


def ready_audio_story(photo, author, seconds=30.0, key="stories/abc.m4a", **extra):
    story = PhotoStory.objects.create(
        photo=photo,
        author=author,
        audio_key=key,
        duration_seconds=seconds,
        status=PhotoStory.Status.READY,
        ready_at=timezone.now(),
        **extra,
    )
    path = story_storage.path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0123456789" * 100)
    return story


# --- Listening, editing and deleting ---------------------------------------------------


def test_the_audio_needs_a_session_and_answers_ranges(client, photo, alice, data_dirs):
    story = ready_audio_story(photo, alice)
    url = reverse("story_audio", args=[story.pk])

    assert client.get(url).status_code == 302
    client.force_login(alice)
    response = client.get(url, HTTP_RANGE="bytes=10-19")
    assert response.status_code == 206 and b"".join(response.streaming_content) == b"0123456789"
    assert response["Content-Type"] == "audio/mp4"


def test_only_the_author_or_an_administrator_changes_a_story(
    client, photo, alice, bob, admin_user, data_dirs
):
    story = ready_audio_story(photo, alice)
    client.force_login(bob)

    edit = reverse("story_edit", args=[story.pk])
    assert client.post(edit, {"text": "Otra cosa"}).status_code == 403
    assert client.post(reverse("story_delete", args=[story.pk])).status_code == 403

    client.force_login(alice)
    client.post(edit, {"text": "De la Feria", "persons": []}, HTTP_X_REQUESTED_WITH="fetch")
    story.refresh_from_db()
    assert story.text == "De la Feria"

    client.force_login(admin_user)
    client.post(reverse("story_delete", args=[story.pk]), HTTP_X_REQUESTED_WITH="fetch")
    assert not PhotoStory.objects.exists()
    assert FileCleanup.objects.filter(kind=FileCleanup.Kind.STORY, name=story.audio_key).exists()
    assert AuditLog.objects.filter(action="story.delete").exists()


def test_vetoed_persons_leave_the_chips_but_not_the_story(client, photo, carmen, alice, bob):
    from catalog.services import vetoes

    story = PhotoStory.objects.create(
        photo=photo, author=bob, text="Con Carmen.", status="ready", ready_at=timezone.now()
    )
    story.persons.set([carmen])
    vetoes.veto(alice, carmen)
    client.force_login(alice)

    section = client.get(reverse("story_section", args=[photo.pk])).content.decode()

    assert "Con Carmen." in section
    assert reverse("person_detail", args=[carmen.pk]) not in section


def test_merging_persons_moves_the_mentions(photo, carmen, alice, admin_user):
    twin = Person.objects.create(display_name="Carmen L.")
    story = PhotoStory.objects.create(photo=photo, author=alice, told_by=twin, text="x")
    story.persons.set([twin])

    person_service.merge_persons(admin_user, twin, carmen)

    story.refresh_from_db()
    assert story.told_by == carmen and list(story.persons.all()) == [carmen]


# --- Gallery, Inicio, points, notifications and export --------------------------------


def test_gallery_filter_and_home(client, photo, alice, bob):
    from tests.catalog.test_colorize_jobs import another_photo

    other = another_photo(photo, 1)
    PhotoStory.objects.create(
        photo=photo, author=bob, text="La Feria.", status="ready", ready_at=timezone.now()
    )
    client.force_login(alice)

    response = client.get(reverse("gallery"), {"stories": "1"})
    shown = [pk for block in response.context["blocks"] for pk in block.ids]
    assert shown == [photo.pk] and other.pk not in shown
    assert "jitem-story" in response.content.decode()
    home = client.get(reverse("home")).content.decode()
    assert "Historias recientes" in home and "La Feria." in home


def test_points_with_minimums_once_per_photo_and_withdrawn(photo, alice):
    assert alice.is_player
    short = ready_audio_story(photo, alice, seconds=5, key="stories/a.m4a")
    stories._became_ready(short)
    assert not ScoreEvent.objects.filter(user=alice, reason="story").exists()

    long = ready_audio_story(photo, alice, seconds=25, key="stories/b.m4a")
    stories._became_ready(long)
    stories.create(alice, photo, text="x" * 250)  # a second one on the same photo
    assert ScoreEvent.objects.filter(user=alice, reason="story").count() == 1

    for story in PhotoStory.objects.filter(photo=photo):
        stories.delete(alice, story)
    assert not ScoreEvent.objects.filter(user=alice, reason="story").exists()


def test_storyteller_badge(photo, alice):
    from tests.catalog.test_colorize_jobs import another_photo

    for index in range(10):
        target = photo if index == 0 else another_photo(photo, index)
        stories.create(alice, target, text="Una historia larga. " * 15)

    assert (
        "storyteller_10" in achievements.check(alice)
        or alice.achievements.filter(code="storyteller_10").exists()
    )


def test_grouped_notification_never_to_the_author(photo, carmen, alice, bob, settings, monkeypatch):
    from notifications.models import NotificationSettings, PushSubscription
    from notifications.services import digest, push

    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = push.generate_vapid_keys()
    settings.NOTIFY_QUIET_HOURS = ""
    sent = []
    monkeypatch.setattr(
        push, "send", lambda sub, payload: sent.append((sub.user_id, payload)) or True
    )
    past = timezone.now() - timezone.timedelta(hours=2)
    for user in (alice, bob):
        PushSubscription.objects.create(
            user=user, endpoint=f"https://p/{user.pk}", p256dh="k", auth="a"
        )
        prefs = NotificationSettings.for_user(user)
        prefs.new_photos = prefs.pending_votes = prefs.resolved = prefs.challenges = False
        prefs.questions = False
        prefs.stories_sent_at = past
        prefs.save()

    for text in ("Primera.", "Segunda."):
        stories.create(alice, photo, text=text, told_by=carmen)
    digest.send_digests()

    assert [user for user, _payload in sent] == [bob.pk]
    payload = sent[0][1]
    assert payload["body"] == "Carmen ha contado 2 historias nuevas"
    assert payload["url"] == reverse("photo_detail", args=[photo.pk]) + "#stories"


def test_story_text_goes_to_the_export(photo, carmen, alice, settings):
    from exporter.services import xmp

    stories.create(alice, photo, text="Ese  día\nllovió.", told_by=carmen)
    photo = Photo.objects.prefetch_related("events").get(pk=photo.pk)

    args = xmp.exiftool_args(photo, "out.xmp")
    assert "-XMP-dc:Description=Historia de Carmen: Ese día llovió." in args
    settings.STORY_EXPORT_TEXT = False
    assert not any(a.startswith("-XMP-dc:Description") for a in xmp.exiftool_args(photo, "o.xmp"))
