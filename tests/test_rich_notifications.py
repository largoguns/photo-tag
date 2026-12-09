"""Rich push notifications (docs/spec/rich-notifications.md): emoji, kind, buttons and
signed images; the new-videos notification; the service worker."""

import datetime
import io
import json

import numpy as np
import pytest
from django.core import signing
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from catalog.models import Face, Person, Photo, Scan
from catalog.services import image_cache, vetoes
from notifications.models import NotificationSettings, PushSubscription
from notifications.services import digest, images, payloads, push
from scanner.services import images as photo_files
from tests.conftest import make_user
from videos.models import VideoJob
from videos.services import storage

pytestmark = pytest.mark.django_db

NOON = datetime.datetime(2026, 11, 11, 11, 0, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def vapid(settings):
    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = push.generate_vapid_keys()
    settings.NOTIFY_QUIET_HOURS = "22-9"


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(push, "send", lambda sub, payload: calls.append((sub, payload)) or True)
    return calls


def subscribe(user, language="es"):
    return PushSubscription.objects.create(
        user=user,
        endpoint=f"https://push.example.com/{user.username}-{language}",
        p256dh="k",
        auth="a",
        language=language,
    )


@pytest.fixture
def family(data_dirs):
    """Two textured photos: Carmen alone; Carmen with Pedro."""
    scan = Scan.objects.create(reviewed=True, sha256="r" * 64, file_name="r.jpg")
    rng = np.random.default_rng(4)
    carmen = Person.objects.create(display_name="Carmen")
    pedro = Person.objects.create(display_name="Pedro")
    photos = []
    for index in range(2):
        name = f"rich_{index}.jpg"
        photo_files.save_photo(rng.integers(0, 255, (600, 800, 3), dtype=np.uint8), name)
        photo_files.make_thumbnails(name)
        photo = Photo.objects.create(scan=scan, file_name=name, index=index, width=800, height=600)
        Face.objects.create(photo=photo, x=100, y=100, w=120, h=140, person=carmen, score=0.9)
        photos.append(photo)
    Face.objects.create(photo=photos[1], x=500, y=200, w=120, h=140, person=pedro, score=0.9)
    return carmen, pedro, photos


def _open(response):
    body = b"".join(response.streaming_content) if response.streaming else response.content
    return Image.open(io.BytesIO(body)).convert("RGB")


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", list(payloads.KINDS))
def test_every_kind_starts_with_its_emoji(kind):
    payload = payloads.build(kind, "Texto", "/x/")
    assert payload["kind"] == kind
    assert payload["title"].startswith(payloads.KINDS[kind].emoji + " ")
    assert payload["tag"] == f"phototag-{kind}"


def test_never_more_than_two_buttons_nor_4_kb():
    buttons = [payloads.action(f"a{i}", "Botón", "/") for i in range(4)]
    payload = payloads.build("questions", "x" * 9000, "/", actions=buttons, image="/n/t.jpg")
    assert len(payload["actions"]) == 2
    assert len(json.dumps(payload, ensure_ascii=False).encode()) <= payloads.MAX_BYTES


def test_digest_buttons_and_urls(alice):
    questions = digest.Digest("questions", {"questions": 2, "photos": []}).payload()
    assert questions["title"] == "❓ Preguntas"
    assert questions["actions"] == [
        {"action": "answer", "title": "Responder", "url": reverse("questions")}
    ]
    challenge = digest.Digest("challenge", {"variant": "votes", "count": 3, "points": 10}).payload()
    assert [a["action"] for a in challenge["actions"]] == ["quiz", "vote"]
    assert "image" not in challenge


def test_birthday_buttons_and_the_candle_for_those_who_are_gone(family):
    carmen, pedro, photos = family
    alive = digest.Digest(
        "birthdays", {"people": [(carmen.pk, 85, False)], "url": "/v/1/", "video_url": "/v/1/"}
    ).payload()
    assert alive["kind"] == "birthdays" and alive["title"].startswith("🎂")
    assert [a["title"] for a in alive["actions"]] == ["Ver su vídeo", "Ver sus fotos"]
    assert alive["actions"][1]["url"] == reverse("gallery") + f"?person={carmen.pk}"
    gone = digest.Digest(
        "birthdays", {"people": [(carmen.pk, 90, True)], "url": "/p/", "video_url": "/v/2/"}
    ).payload()
    assert gone["kind"] == "memorial" and gone["title"].startswith("🕯️")
    assert gone["actions"][0]["title"] == "Ver su vídeo de recuerdo"


def test_buttons_in_the_subscription_language(alice, sent, family):
    carmen, pedro, photos = family
    subscribe(alice, "en")
    digest.deliver(alice, digest.Digest("questions", {"questions": 1, "photos": []}))
    ((_sub, payload),) = sent
    assert payload["title"] == "❓ Questions" and payload["actions"][0]["title"] == "Answer"


# ---------------------------------------------------------------------------
# Signed images
# ---------------------------------------------------------------------------


def test_a_valid_token_serves_the_image_without_a_session(client, alice, family):
    carmen, pedro, photos = family
    url = images.url_for(images.PHOTOS, [photos[0].pk], alice)
    response = client.get(url)  # nobody logged in
    assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"
    assert response["Cache-Control"].startswith("private, max-age=")
    assert not response.has_header("Vary")
    image = _open(response)
    assert image.size == (1024, 512)


def test_expired_tampered_or_foreign_tokens_are_404(client, alice, bob, family, monkeypatch):
    carmen, pedro, photos = family
    url = images.url_for(images.PHOTOS, [photos[0].pk], alice)
    token = url.split("/n/")[1].removesuffix(".jpg")
    assert client.get(reverse("notify_image", args=[token[:-2] + "xx"])).status_code == 404
    forged = signing.TimestampSigner(salt="otra").sign_object(
        {"k": "photos", "o": [photos[1].pk], "u": bob.pk}
    )
    assert client.get(reverse("notify_image", args=[forged])).status_code == 404
    other = signing.TimestampSigner(salt=images.SALT).sign_object(
        {"k": "nope", "o": [photos[1].pk], "u": bob.pk}
    )
    assert client.get(reverse("notify_image", args=[other])).status_code == 404
    later = timezone.now().timestamp() + 73 * 3600
    monkeypatch.setattr(images.time, "time", lambda: later)
    monkeypatch.setattr(signing.time, "time", lambda: later)
    assert client.get(url).status_code == 404


def test_images_are_landscape_and_small(alice, family):
    carmen, pedro, photos = family
    for kind, ids in ((images.PHOTOS, [p.pk for p in photos]), (images.FACES, [carmen.pk])):
        data = images.render({"k": kind, "o": ids, "u": alice.pk})
        image = Image.open(io.BytesIO(data))
        assert image.size == (1024, 512) and len(data) <= images.MAX_BYTES


def test_birthday_with_three_faces_and_in_black_and_white_for_those_gone(alice, family):
    carmen, pedro, photos = family
    rosa = Person.objects.create(display_name="Rosa")
    Face.objects.create(photo=photos[0], x=450, y=300, w=120, h=140, person=rosa, score=0.9)
    color = Image.open(
        io.BytesIO(
            images.render({"k": "faces", "o": [carmen.pk, pedro.pk, rosa.pk], "u": alice.pk})
        )
    )
    gray = Image.open(
        io.BytesIO(images.render({"k": "faces", "o": [carmen.pk], "u": alice.pk, "g": 1}))
    )
    hsv = np.asarray(gray.convert("HSV"), np.float32)
    assert hsv[..., 1].mean() < 3  # no colour left
    assert np.asarray(color.convert("HSV"), np.float32)[..., 1].mean() > 6


def test_faces_the_recipient_vetoed_are_blurred(alice, bob, family):
    carmen, pedro, photos = family
    vetoes.veto(alice, pedro)
    alice.refresh_from_db()
    data = {"k": "photos", "o": [photos[1].pk]}
    blurred = np.asarray(Image.open(io.BytesIO(images.render({**data, "u": alice.pk}))), np.float32)
    plain = np.asarray(Image.open(io.BytesIO(images.render({**data, "u": bob.pk}))), np.float32)
    assert np.abs(blurred - plain).mean() > 1


def test_a_failed_image_still_sends_the_notification(alice, sent, family, monkeypatch):
    carmen, pedro, photos = family
    subscribe(alice)
    monkeypatch.setattr(images, "render", lambda data: 1 / 0)
    digest.deliver(alice, digest.Digest("questions", {"questions": 1, "photos": [photos[0].pk]}))
    ((_sub, payload),) = sent
    assert "image" not in payload


def test_without_the_images_preference_there_is_no_image(alice, sent, family):
    carmen, pedro, photos = family
    subscribe(alice)
    prefs = NotificationSettings.for_user(alice)
    prefs.images = False
    prefs.save()
    digest.deliver(alice, digest.Digest("questions", {"questions": 1, "photos": [photos[0].pk]}))
    assert "image" not in sent[0][1]
    prefs.images = True
    prefs.save()
    digest.deliver(alice, digest.Digest("questions", {"questions": 1, "photos": [photos[0].pk]}))
    assert sent[1][1]["image"].startswith("/n/")


def test_anecdotes_and_challenges_never_carry_an_image(alice, family):
    for item in (
        digest.Digest("anecdotes", {"anecdotes": 2}),
        digest.Digest("challenge", {"variant": "photos", "count": 3, "points": 1}),
        digest.Digest("pending_votes", {"proposals": 2}),
        digest.Digest("reviews", {"events": 1, "locations": 0}),
    ):
        assert item.image(alice) is None


def test_expired_notification_images_are_cleaned(alice, family, settings):
    import os
    import time

    carmen, pedro, photos = family
    images.url_for(images.PHOTOS, [photos[0].pk], alice)
    (cached,) = (image_cache.root() / "notify").iterdir()
    assert image_cache.cleanup() == 0
    old = time.time() - settings.NOTIFY_IMAGE_TTL_HOURS * 3600 - 60
    os.utime(cached, (old, old))
    assert image_cache.cleanup() == 1 and not cached.exists()


# ---------------------------------------------------------------------------
# New videos
# ---------------------------------------------------------------------------


@pytest.fixture
def videos(settings, tmp_path, alice, family):
    settings.VIDEOS_DIR = tmp_path / "videos-storage"
    carmen, pedro, photos = family
    thumb = tmp_path / "thumb.jpg"
    Image.new("RGB", (640, 640), (200, 120, 60)).save(thumb)

    def make(user=None, origin=VideoJob.Origin.AUTO, person=None, **options):
        video_key, thumbnail_key = storage.new_keys()
        storage.store(thumb, thumbnail_key)
        return VideoJob.objects.create(
            requested_by=user,
            origin=origin,
            source_type=VideoJob.SourceType.PERSON,
            person=person or carmen,
            style=VideoJob.Style.YEARS,
            title="La abuela Carmen",
            status=VideoJob.Status.DONE,
            finished_at=timezone.now(),
            video_key=video_key,
            thumbnail_key=thumbnail_key,
            options=options,
        )

    return make


def test_new_videos_grouped_never_to_their_creator_nor_birthdays(alice, bob, family, videos):
    carmen, pedro, photos = family
    since = timezone.now() - datetime.timedelta(hours=1)
    auto = videos()
    mine = videos(alice, VideoJob.Origin.MANUAL)
    videos(origin=VideoJob.Origin.AUTO, birthday={"year": 2026})
    found = digest.videos_for(alice, since)
    assert found == {"videos": 1, "video": auto.pk, "title": "La abuela Carmen"}
    one = digest.Digest("videos", found).payload()
    assert one["title"] == "🎬 Nuevo vídeo: La abuela Carmen"
    assert one["url"] == reverse("video_detail", args=[auto.pk])
    assert one["actions"][0]["title"] == "Ver vídeo"
    both = digest.videos_for(bob, since)
    assert both["videos"] == 2 and both["video"] == mine.pk
    assert digest.Digest("videos", both).payload()["title"] == "🎬 2 vídeos nuevos"


def test_new_videos_respect_vetoes_and_carry_the_thumbnail(alice, family, videos):
    carmen, pedro, photos = family
    videos(person=pedro)
    since = timezone.now() - datetime.timedelta(hours=1)
    vetoes.veto(alice, pedro)
    alice.refresh_from_db()
    assert digest.videos_for(alice, since) is None
    other = make_user("other")
    found = digest.videos_for(other, since)
    url = digest.Digest("videos", found).image(other)
    data = images.read(url.split("/n/")[1].removesuffix(".jpg"))[0]
    assert data["k"] == "video"
    image = Image.open(io.BytesIO(images.render(data)))
    assert image.size == (1024, 512)
    assert image.getpixel((512, 256)) != (200, 120, 60)  # the ▶ over the thumbnail


def test_the_preference_is_offered(alice):
    from notifications.forms import NotificationSettingsForm

    form = NotificationSettingsForm(instance=NotificationSettings.for_user(alice))
    assert "new_videos" in form.fields and "images" in form.fields
    assert "pantalla de bloqueo" in str(form.fields["images"].help_text)


# ---------------------------------------------------------------------------
# Service worker
# ---------------------------------------------------------------------------


def test_the_service_worker_knows_every_kind_and_opens_the_button_url(client):
    script = client.get("/sw.js").content.decode()
    kinds = json.loads(script.split("const KINDS = ", 1)[1].split(";\n", 1)[0])
    assert set(kinds) == set(payloads.KINDS)
    assert kinds["birthdays"]["vibrate"] == [100, 50, 100, 50, 200]
    assert kinds["memorial"]["vibrate"] == [200] and kinds["videos"]["renotify"]
    assert not kinds["questions"]["renotify"]
    assert 'kind.icon || "' in script  # unknown kinds: the app's icon
    assert "data.actions[event.action]" in script


def test_every_notification_icon_exists():
    from pathlib import Path

    from django.conf import settings

    folder = Path(settings.BASE_DIR) / "static" / "notifications"
    for info in payloads.KINDS.values():
        assert (folder / f"{info.icon}.png").is_file()
        assert (folder / f"{info.icon}-badge.png").is_file()
