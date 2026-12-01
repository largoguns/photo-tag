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
        "items": [{"kind": "face", "pk": pk, "year": 1950 + pk} for pk in range(items)],
    }
    defaults.update(fields)
    return VideoJob.objects.create(requested_by=user, origin=origin, **defaults)
