from pathlib import Path

import cv2
import numpy as np
import pytest

from accounts.models import Role, User
from catalog.models import EventType, Face, Photo, Scan

# Test levels (AGENTS.md, «Tests»): smoke and unit run on every change; these heavy ones only
# when their area changes, when their file is named, with --heavy or with -m.
HEAVY = ("image", "video", "migration", "slow")


def pytest_addoption(parser):
    parser.addoption(
        "--heavy",
        action="store_true",
        help="Also run the image, video, migration and slow tests.",
    )


# Models the suite runs for real (face detection in the pipeline, embeddings, scenes…).
# They are not in the repository (models/remote.json); the big optional ones skip instead.
CORE_MODELS = (
    "YUNET_MODEL_PATH",
    "SFACE_MODEL_PATH",
    "SCENE_MODEL_PATH",
    "FACE_MESH_MODEL_PATH",
)


def pytest_sessionstart(session):
    from django.conf import settings

    missing = [
        Path(getattr(settings, name)).name
        for name in CORE_MODELS
        if not Path(getattr(settings, name)).is_file()
    ]
    if missing:
        raise pytest.UsageError(
            f"Missing models: {', '.join(missing)}. Download them once with:\n"
            "  python scripts/fetch_models.py models/remote.json models"
        )


def pytest_collection_modifyitems(config, items):
    if config.getoption("--heavy") or config.getoption("markexpr"):
        return
    base = Path(config.invocation_params.dir)
    named = set()
    for arg in config.args:
        path = (base / arg.split("::")[0]).resolve()
        if path.is_file():
            named.add(path)
    keep, heavy = [], []
    for item in items:
        is_heavy = any(item.get_closest_marker(name) for name in HEAVY)
        (heavy if is_heavy and item.path.resolve() not in named else keep).append(item)
    if heavy:
        config.hook.pytest_deselected(items=heavy)
        items[:] = keep


@pytest.fixture(autouse=True)
def colorize_engines_measured(settings):
    """Most tests have no engine measurements: users may use every available engine. The
    tests of the resource control turn the requirement back on
    (docs/spec/colorize-engines.md)."""
    settings.COLORIZE_REQUIRE_BENCHMARK = False


@pytest.fixture(autouse=True)
def empty_cache():
    """Inicio caches what everyone shares (catalog/services/home.py): never between tests."""
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def archive_answer_forgotten():
    """The archive's «is it mounted?» is cached for 30 s (drive-storage.md): never between
    tests."""
    from catalog.services import archive

    archive.reset()
    yield
    archive.reset()


@pytest.fixture(autouse=True)
def image_cache_dir(settings, tmp_path):
    """Every test has its own image cache (catalog/services/image_cache.py): ids and
    versions repeat between tests, so a shared folder would serve another test's image."""
    settings.CACHE_DIR = tmp_path / "cache"


@pytest.fixture(autouse=True)
def _no_moods(settings):
    """No anecdote tones unless a test asks for them (`moods`): the text AI is not asked
    for them and the other tests keep their exact calls."""
    settings.ANECDOTE_MOODS = []


@pytest.fixture
def moods(settings):
    """The default tones (docs/spec/anecdote-videos.md, 3.5)."""
    settings.ANECDOTE_MOODS = ["Divertido", "Emotivo", "Nostálgico", "Tierno", "Aventura"]


@pytest.fixture
def anecdote_game(settings):
    """The anecdote game on (docs/spec/anecdotes.md): the quiz, the questions, the hidden
    names and the riddle videos. Off by default (story mode)."""
    settings.ANECDOTE_GAME = True


@pytest.fixture
def data_dirs(settings, tmp_path):
    """Point every data directory at a fresh temporary tree."""
    settings.DATA_DIR = tmp_path
    settings.SCANS_INBOX_DIR = tmp_path / "scans" / "inbox"
    settings.SCANS_PROCESSED_DIR = tmp_path / "scans" / "processed"
    settings.SCANS_DELETED_DIR = tmp_path / "scans" / "deleted"
    settings.PHOTOS_DIR = tmp_path / "photos"
    # Thumbnails and previews on the local SSD, apart from the archive (drive-storage.md).
    settings.LOCAL_DIR = tmp_path / "local"
    settings.THUMBS_DIR = tmp_path / "local" / "thumbs"
    settings.PREVIEWS_DIR = tmp_path / "local" / "previews"
    settings.ARCHIVE_DIR = tmp_path / "archive"
    settings.LOCAL_COPY_DIR = tmp_path / "local-copy"
    settings.EXPORT_DIR = tmp_path / "export"
    settings.BACKUPS_DIR = tmp_path / "backups"
    settings.INCOMING_DIR = tmp_path / "scans" / "incoming"
    settings.STORIES_INCOMING_DIR = settings.INCOMING_DIR / "stories"
    settings.VISITS_INCOMING_DIR = settings.INCOMING_DIR / "visits"
    settings.NOW_INCOMING_DIR = settings.INCOMING_DIR / "now"
    settings.MOBILE_INCOMING_DIR = settings.INCOMING_DIR / "mobile"
    settings.MOBILE_SHOTS_DIR = tmp_path / "scans" / "mobile"
    for path in (
        settings.SCANS_INBOX_DIR,
        settings.SCANS_PROCESSED_DIR,
        settings.THUMBS_DIR,
        settings.EXPORT_DIR,
        settings.BACKUPS_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)
    return tmp_path


def make_user(username, role=Role.COLLABORATOR, **extra):
    user = User.objects.create_user(username=username, password="Contrasena-segura-1", **extra)
    user.role = role
    user.must_change_password = extra.get("must_change_password", False)
    user.save()
    return user


@pytest.fixture
def superadmin(db):
    return make_user("root", Role.SUPERADMIN)


@pytest.fixture
def admin_user(db):
    return make_user("admin1", Role.ADMIN)


@pytest.fixture
def alice(db):
    return make_user("alice", display_name="Alicia")


@pytest.fixture
def bob(db):
    return make_user("bob", display_name="Roberto")


@pytest.fixture
def carol(db):
    return make_user("carol", display_name="Carolina")


@pytest.fixture(autouse=True)
def _corners_with_fake_lama(monkeypatch):
    """Rounded corners (docs/spec/rounded-corners.md) are filled only with LaMa, which
    takes seconds to load and run: the tests use a stand-in with the same interface. Tests
    without the model set `lama_available` back to False; the test of LaMa itself restores
    both."""
    import cv2

    from scanner.services import corners

    monkeypatch.setattr(corners, "lama_available", lambda: True)
    monkeypatch.setattr(
        corners,
        "_load_lama",
        lambda stack: lambda image, holes: cv2.inpaint(image, holes, 5, cv2.INPAINT_TELEA),
    )


@pytest.fixture
def boda(db):
    """«Boda» as a free-text event type: most tests are about events in general. Events of
    persons (subjects > 0, as Boda is by default) have their own tests."""
    EventType.objects.filter(name="Boda").update(subjects=EventType.Subjects.NONE)
    return EventType.objects.get(name="Boda")


@pytest.fixture
def photo(db, data_dirs):
    """A stored 800x600 photo with two automatically detected faces."""
    scan = Scan.objects.create(reviewed=True, sha256="a" * 64, file_name="scan.jpg")
    image = np.full((600, 800, 3), 128, np.uint8)
    file_name = "aaaaaaaaaaaa_00.jpg"
    from scanner.services import images

    images.save_photo(image, file_name)
    images.make_thumbnails(file_name)
    photo = Photo.objects.create(scan=scan, file_name=file_name, index=0, width=800, height=600)
    Face.objects.create(photo=photo, x=100, y=100, w=80, h=100, score=0.9)
    Face.objects.create(photo=photo, x=500, y=200, w=60, h=80, score=0.8)
    return photo


def synthetic_scan(specs, size=(1754, 1240), seed=0):
    """White A4-like page with coloured rotated rectangles: specs = [(center, size, angle)]."""
    rng = np.random.default_rng(seed)
    page = np.full((*size, 3), 248, np.uint8)
    page = cv2.add(page, rng.integers(0, 6, page.shape, dtype=np.uint8))
    for center, rect_size, angle in specs:
        box = cv2.boxPoints((center, rect_size, angle)).astype(np.int32)
        color = [int(c) for c in rng.integers(30, 190, 3)]
        cv2.fillPoly(page, [box], color)
        # A different composition per photo (blobs at random spots), like real pictures.
        radius = int(min(rect_size) / 6)
        for _ in range(3):
            dx, dy = (rng.uniform(-0.3, 0.3, 2) * np.array(rect_size)).astype(int)
            cx, cy = int(center[0]) + int(dx), int(center[1]) + int(dy)
            shade = [int(c) for c in rng.integers(0, 150, 3)]
            cv2.circle(page, (cx, cy), radius, shade, -1)
    return page


FOUR_PHOTOS = [
    ((330, 420), (500, 360), -8),
    ((900, 430), (380, 520), 5),
    ((330, 1250), (520, 380), 12),
    ((900, 1250), (400, 500), -3),
]
