import pytest

from videos.services import engine, timing
from videos.services.styles.ken_burns import KenBurnsStyle
from videos.services.styles.years import YearsStyle


def _selection(count, chapters=0):
    items = []
    for index in range(count):
        chapter = str(1980 + index % chapters) if chapters else ""
        items.append(engine.Item(engine.PHOTO, index, 1980, chapter=chapter))
    items.sort(key=lambda item: item.chapter)
    return engine.Selection("Vídeo", items)


@pytest.mark.parametrize(
    "style,selection",
    [
        (YearsStyle(), _selection(20)),
        (KenBurnsStyle(), _selection(20)),
        (KenBurnsStyle(), _selection(20, chapters=5)),
    ],
)
@pytest.mark.parametrize("song", [60, 90, 120])
def test_the_video_lasts_as_long_as_the_song(style, selection, song):
    hold = timing.fit_hold(style, selection, song)
    low, high = style.HOLD_LIMITS
    if low < hold < high:
        assert style.estimate(selection, hold) == pytest.approx(song)


def test_limits_per_element():
    years, ken_burns = YearsStyle(), KenBurnsStyle()
    few = _selection(3)
    assert timing.fit_hold(years, few, 600) == 4.0  # a long song: at most 4 s per face
    assert timing.fit_hold(years, _selection(50), 20) == 0.8  # a short one: at least 0.8 s
    assert timing.fit_hold(ken_burns, few, 600) == 6.0
    assert timing.fit_hold(ken_burns, _selection(40), 30) == 2.0


def test_never_longer_than_the_maximum(settings):
    settings.VIDEO_MAX_DURATION_SECONDS = 300
    style, selection = KenBurnsStyle(), _selection(60)
    hold = timing.fit_hold(style, selection, 1000)
    assert style.estimate(selection, hold) <= 300 + 1e-6


def test_natural_length_uses_the_default_hold():
    style, selection = YearsStyle(), _selection(10)
    assert timing.natural_seconds(style, selection) == pytest.approx(style.estimate(selection, 1.5))
