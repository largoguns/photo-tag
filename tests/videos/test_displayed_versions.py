"""Videos show the best version of each photo unless the originals are chosen
(docs/spec/display.md, docs/spec/videos.md)."""

import cv2
import pytest

from catalog.models import EventType, Photo, PhotoVariant
from catalog.services import display
from tests.catalog.test_display import add_variant
from tests.videos.conftest import make_photo
from videos.forms import VersionFields
from videos.models import VideoJob
from videos.services import engine
from videos.services.sources import event as event_source

pytestmark = pytest.mark.django_db


@pytest.fixture
def coloured(photo, monkeypatch):
    monkeypatch.setattr(display, "_aspect_fits", {})
    add_variant(photo, "colorized")
    display.refresh(photo)
    return Photo.objects.get(pk=photo.pk)


def item(photo):
    return engine.Item(kind=engine.PHOTO, pk=photo.pk)


def test_the_image_of_a_video_is_the_version_shown(coloured):
    assert abs(engine.load_item_image(item(coloured)).mean() - 220) < 3
    assert abs(engine.load_item_image(item(coloured), "original").mean() - 128) < 3


@pytest.mark.parametrize(("versions", "grey"), [(True, 220), (False, 128)])
def test_the_render_follows_the_option(coloured, versions, grey):
    context = engine.RenderContext(canvas=None, versions=versions)
    assert abs(context.load_image(item(coloured)).mean() - grey) < 3


def test_a_version_of_another_size_keeps_the_boxes_in_place(photo, monkeypatch):
    monkeypatch.setattr(display, "_aspect_fits", {})
    add_variant(photo, "colorized", size=(1600, 1200))
    display.refresh(photo)
    image = engine.load_item_image(item(photo))
    assert image.shape[:2] == (photo.height, photo.width)
    assert cv2.mean(image)[0] > 200


def test_better_versions_is_on_by_default():
    assert VideoJob._meta.get_field("versions").default is True
    assert VersionFields.base_fields["versions"].initial is True


def test_the_fingerprints_follow_the_version_shown(boda_photos):
    """A new version marks the videos that show it as out of date, not the ones made with
    the originals."""
    photos, select = boda_photos
    shown, originals = select().fingerprint(), select().fingerprint(versions=False)
    PhotoVariant.objects.create(photo=photos[0], kind="colorized", image_key="c.jpg")
    display.refresh(photos[0])
    assert select().fingerprint() != shown
    assert select().fingerprint(versions=False) == originals


@pytest.fixture
def boda_photos(db):
    kind = EventType.objects.get(name="Boda")
    EventType.objects.filter(pk=kind.pk).update(subjects=EventType.Subjects.NONE)
    photos = [make_photo(kind, "Ana y Luis", year=year) for year in (1985, 1986)]
    return photos, lambda: event_source.select(kind, "Ana y Luis")
