import cv2
import numpy as np
import pytest

from videos.models import VideoJob
from videos.services import engine
from videos.services.timeline import Clip

SYNTHETIC_STYLE = "synthetic"


def synthetic_image(seed, size=(480, 640)):
    """A coloured picture with a few blobs, different for each seed."""
    rng = np.random.default_rng(seed)
    image = np.full((*size, 3), [int(c) for c in rng.integers(40, 200, 3)], np.uint8)
    for _ in range(4):
        center = (int(rng.integers(0, size[1])), int(rng.integers(0, size[0])))
        color = [int(c) for c in rng.integers(0, 255, 3)]
        cv2.circle(image, center, int(rng.integers(20, 120)), color, -1)
    return image


def load_synthetic(item):
    return synthetic_image(item.pk)


class SyntheticStyle:
    """Each item shown still for `hold` seconds, with 0.8 s crossfades."""

    def __init__(self, hold=2.0):
        self.hold = hold

    def clips(self, selection, ctx):
        from videos.services import canvas

        clips = []
        for item in selection.items:
            frame = canvas.fit_with_blur(ctx.load_image(item), ctx.canvas)
            clips.append(Clip(self.hold, lambda t, f=frame: f, fade_in=0.8))
        return clips


@pytest.fixture
def synthetic_style():
    style = SyntheticStyle()
    engine.register_style(SYNTHETIC_STYLE, style)
    yield style
    engine.STYLES.pop(SYNTHETIC_STYLE, None)


@pytest.fixture
def videos_dir(settings, tmp_path):
    settings.VIDEOS_DIR = tmp_path / "videos-storage"
    return settings.VIDEOS_DIR


def make_job(user=None, origin=VideoJob.Origin.MANUAL, items=3, **fields):
    defaults = {
        "source_type": VideoJob.SourceType.PERSON,
        "style": SYNTHETIC_STYLE,
        "title": "La abuela Carmen",
        "year_from": 1950,
        "year_to": 2010,
        "items": (
            [{"kind": "face", "pk": pk, "year": 1950 + pk} for pk in range(items)]
            if isinstance(items, int)
            else items
        ),
    }
    defaults.update(fields)
    return VideoJob.objects.create(requested_by=user, origin=origin, **defaults)


# ---------------------------------------------------------------------------
# Faces of a person with dates and landmarks (no image files needed)
# ---------------------------------------------------------------------------

_scan_counter = iter(range(1, 10**6))


def frontal_landmarks(x, y, w, h, turn=0.0):
    """5 plausible points inside a face box; `turn` moves the nose sideways (0..1)."""
    nose_x = x + w * (0.5 + 0.3 * turn)
    return [
        [x + 0.3 * w, y + 0.4 * h],
        [x + 0.7 * w, y + 0.4 * h],
        [nose_x, y + 0.58 * h],
        [x + 0.35 * w, y + 0.78 * h],
        [x + 0.65 * w, y + 0.78 * h],
    ]


def make_face(person, year=None, precision="year", h=120, turn=0.0, sharpness=50.0, **photo):
    import datetime

    from catalog.models import Face, Photo, Scan

    n = next(_scan_counter)
    scan = Scan.objects.create(reviewed=True, sha256=f"{n:064d}", file_name=f"scan{n}.jpg")
    event_type = photo.pop("event_type", None)
    description = photo.pop("event_description", "")
    picture = Photo.objects.create(
        scan=scan,
        file_name=f"{n:012d}_00.jpg",
        index=0,
        width=800,
        height=600,
        date_value=datetime.date(year, 1, 1) if year else None,
        date_precision=precision if year else "",
        **photo,
    )
    if event_type is not None:
        from tests.helpers import add_event

        add_event(picture, event_type, description)
    x, y, w = 100, 100, h
    landmarks = frontal_landmarks(x, y, w, h, turn)
    return Face.objects.create(
        photo=picture,
        x=x,
        y=y,
        w=w,
        h=h,
        score=0.9,
        person=person,
        landmarks=landmarks,
        sharpness=sharpness,
    )


def make_photo(
    event_type=None,
    description="",
    year=None,
    precision="year",
    date=None,
    scan=None,
    index=0,
    phash="",
    sharpness=10.0,
    size=(800, 600),
    faces=(),
    **fields,
):
    """A photo row (no file) with an accepted event/date and faces [(x, y, w, h, person)]."""
    import datetime

    from catalog.models import Face, Photo, Scan

    if scan is None:
        n = next(_scan_counter)
        scan = Scan.objects.create(reviewed=True, sha256=f"{n:064d}", file_name=f"scan{n}.jpg")
    if date is None and year:
        date = datetime.date(year, 1, 1)
    photo = Photo.objects.create(
        scan=scan,
        file_name=f"{scan.pk:08d}_{index:02d}.jpg",
        index=index,
        width=size[0],
        height=size[1],
        date_value=date,
        date_precision=precision if date else "",
        phash=phash,
        sharpness=sharpness,
        **fields,
    )
    if event_type is not None:
        from tests.helpers import add_event

        add_event(photo, event_type, description)
    for x, y, w, h, person in faces:
        Face.objects.create(photo=photo, x=x, y=y, w=w, h=h, score=0.9, person=person)
    return photo


@pytest.fixture
def navidrome(settings, monkeypatch):
    """Navidrome configured and answered by a fake server; the music cache is empty."""
    from django.core.cache import cache

    from tests.videos.fake_navidrome import FakeNavidrome
    from videos.services import subsonic

    settings.NAVIDROME_URL = "http://192.0.2.10:4533"
    settings.NAVIDROME_USER = "phototag"
    settings.NAVIDROME_PASSWORD = "test-password"
    settings.NAVIDROME_PLAYLIST = "PhotoTag"
    settings.NAVIDROME_PLAYLIST_SHAREABLE = ""
    from videos.services import runner

    fake = FakeNavidrome()
    monkeypatch.setattr(subsonic.urllib.request, "urlopen", fake.urlopen)
    monkeypatch.setattr(runner, "MUSIC_RETRY_WAITS", (0, 0))  # failed downloads retry at once
    cache.clear()
    yield fake
    cache.clear()
