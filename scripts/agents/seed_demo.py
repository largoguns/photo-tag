"""Fill a local (throw-away) database with demo data to look at every screen.

Usage (never against the real database):
    export DJANGO_DEBUG=1 DATA_DIR=/tmp/phototag-demo DATABASE_URL=sqlite:////tmp/phototag-demo/db.sqlite3
    python manage.py migrate
    python scripts/agents/seed_demo.py
    python scripts/agents/seed_demo.py --many 3000   # plus N extra photos (gallery at scale)
    python scripts/agents/seed_demo.py --crowd       # only the photo with 24 faces (faces-cleanup)

Creates the users demo (superadmin) and maria (collaborator), both with the password
"Demo-Password-1", several synthetic scans with dated photos in different years and a
decade, accepted people and open proposals.
"""

import datetime
import os
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "phototag.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.models import Role, User  # noqa: E402
from catalog.models import Anecdote, EventType, Face, Person, Photo, PhotoEvent  # noqa: E402
from catalog.services import display, voting  # noqa: E402
from scanner.services import pipeline  # noqa: E402

PASSWORD = "Demo-Password-1"


def user(username, role, display_name):
    obj, _ = User.objects.get_or_create(username=username)
    obj.role, obj.display_name, obj.must_change_password = role, display_name, False
    obj.set_password(PASSWORD)
    obj.save()
    return obj


def synthetic_scan(seed):
    rng = np.random.default_rng(seed)
    page = np.full((1754, 1240, 3), 248, np.uint8)
    layout = [
        ((330, 420), (520, 380)),
        ((900, 430), (380, 520)),
        ((330, 1250), (380, 520)),
        ((900, 1250), (520, 380)),
    ]
    for index, (center, size) in enumerate(layout):
        angle = float(rng.uniform(-8, 8))
        colour = [int(c) for c in rng.integers(40, 200, 3)]
        if index == 0:  # a print with rounded corners (rounded-corners.md)
            mask = rounded_print_mask(page.shape[:2], center, size, angle, radius=30)
            page[mask > 0] = colour
            continue
        box = cv2.boxPoints((center, size, angle)).astype(np.int32)
        cv2.fillPoly(page, [box], colour)
    return page


def rounded_print_mask(shape, center, size, angle, radius):
    """A print of `size` with rounded corners of `radius`, turned `angle` about `center`."""
    width, height = size
    flat = np.zeros((height, width), np.uint8)
    cv2.rectangle(flat, (radius, 0), (width - radius - 1, height - 1), 255, -1)
    cv2.rectangle(flat, (0, radius), (width - 1, height - radius - 1), 255, -1)
    for cx, cy in (
        (radius, radius),
        (width - radius - 1, radius),
        (width - radius - 1, height - radius - 1),
        (radius, height - radius - 1),
    ):
        cv2.circle(flat, (cx, cy), radius, 255, -1)
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), -angle, 1)
    matrix[:, 2] += (center[0] - width / 2, center[1] - height / 2)
    return cv2.warpAffine(flat, matrix, (shape[1], shape[0]), flags=cv2.INTER_NEAREST)


def drawn_face_photo(seed, size=(700, 900), scale_range=(0.8, 1.4), scenery=False):
    """A photo with a drawn face at a random place, size and tilt, and its 5 landmarks.

    YuNet would not find a drawing, so the landmarks are given (as the worker stores
    them for real faces): enough to see «Paso de los años» keep the eyes still.
    """
    rng = np.random.default_rng(seed)
    height, width = size
    image = np.zeros((height, width, 3), np.uint8)
    top, bottom = rng.integers(60, 200, 3), rng.integers(60, 200, 3)
    for row in range(height):
        image[row] = top + (bottom - top) * row / height
    for _ in range(12 if scenery else 0):  # a different scene for each photo
        x0, y0 = int(rng.integers(0, width)), int(rng.integers(0, height))
        x1, y1 = x0 + int(rng.integers(60, 400)), y0 + int(rng.integers(60, 400))
        colour = [int(c) for c in rng.integers(30, 230, 3)]
        cv2.rectangle(image, (x0, y0), (x1, y1), colour, -1)
    scale = rng.uniform(*scale_range)
    angle = np.radians(rng.uniform(-15, 15))
    center = np.array([rng.uniform(0.35, 0.65) * width, rng.uniform(0.35, 0.6) * height])
    rotation = scale * np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])

    def at(x, y):
        return rotation @ np.array([x, y], float) + center

    def pt(x, y):
        return tuple(int(v) for v in at(x, y))

    hair = [int(c) for c in rng.integers(20, 120, 3)]
    axes = (int(95 * scale), int(125 * scale))
    tilt = float(np.degrees(angle))
    cv2.ellipse(image, pt(0, -25), (int(105 * scale), int(130 * scale)), tilt, 0, 360, hair, -1)
    cv2.ellipse(image, pt(0, 10), axes, tilt, 0, 360, (150, 180, 225), -1)
    eyes = [(-35, -15), (35, -15)]
    for x, y in eyes:
        cv2.circle(image, pt(x, y), int(9 * scale), (255, 255, 255), -1)
        cv2.circle(image, pt(x, y), int(5 * scale), (60, 40, 20), -1)
    cv2.line(image, pt(0, -5), pt(0, 25), (110, 130, 180), max(2, int(4 * scale)))
    cv2.ellipse(
        image, pt(0, 50), (int(28 * scale), int(10 * scale)), tilt, 0, 180, (70, 70, 170), 3
    )
    landmarks = [at(x, y).round(1).tolist() for x, y in [*eyes, (0, 25), (-25, 50), (25, 50)]]
    corners = np.array([at(x, y) for x in (-95, 95) for y in (-115, 135)])
    (x0, y0), (x1, y1) = corners.min(axis=0), corners.max(axis=0)
    box = (int(x0), int(y0), int(x1 - x0), int(y1 - y0))
    return image, landmarks, box


def seed_person_video(demo):
    """«Abuela Rosa»: accepted faces in six years, ready for «Crear vídeo» (videos)."""
    from catalog.models import Person, Scan
    from scanner.services import images

    rosa = Person.objects.create(display_name="Rosa", honorific="Abuela", created_by=demo)
    for index, year in enumerate((1956, 1968, 1975, 1983, 1994, 2006)):
        image, landmarks, (x, y, w, h) = drawn_face_photo(100 + index)
        scan = Scan.objects.create(
            reviewed=True, sha256=f"{9000 + index:064d}", file_name=f"rosa-{year}.png"
        )
        file_name = f"rosa{year}_00.jpg"
        images.save_photo(image, file_name)
        images.make_thumbnails(file_name)
        photo = Photo.objects.create(
            scan=scan,
            file_name=file_name,
            index=0,
            width=image.shape[1],
            height=image.shape[0],
            date_value=datetime.date(year, 1, 1),
            date_precision="year",
        )
        Face.objects.create(
            photo=photo,
            x=x,
            y=y,
            w=w,
            h=h,
            score=0.95,
            person=rosa,
            landmarks=landmarks,
            sharpness=40.0 + index,
        )
    return rosa


def seed_event_video(demo):
    """«Boda de Rosa y Antonio»: 10 photos with small faces and a near-identical copy."""
    from catalog.models import Scan
    from scanner.services import dedupe, images, scene

    boda = EventType.objects.get(name="Boda")
    scan = Scan.objects.create(reviewed=True, sha256=f"{9100:064d}", file_name="boda-rosa.png")
    for index in range(11):
        seed = 200 + min(index, 9)  # the last one repeats the previous photo
        image, landmarks, (x, y, w, h) = drawn_face_photo(seed, (720, 1080), (0.35, 0.6), True)
        file_name = f"boda{index:02d}_00.jpg"
        images.save_photo(image, file_name)
        images.make_thumbnails(file_name)
        photo = Photo.objects.create(
            scan=scan,
            file_name=file_name,
            index=index,
            width=image.shape[1],
            height=image.shape[0],
            date_value=datetime.date(1975, 6, 14),
            date_precision="exact",
            phash=dedupe.dhash(image),
            sharpness=scene.compute_sharpness(image),
        )
        PhotoEvent.objects.create(
            photo=photo, event_type=boda, description="Boda de Rosa y Antonio"
        )
        Face.objects.create(photo=photo, x=x, y=y, w=w, h=h, score=0.95, landmarks=landmarks)


def seed_theme_videos(rosa):
    """Christmases over the years (two a year, one by decade, a copy); Rosa in some."""
    from catalog.models import Scan
    from scanner.services import dedupe, images, scene

    navidad = EventType.objects.get(name="Navidad")
    years = [(1968, "year"), (1970, "decade"), (1975, "year"), (1982, "year"), (1990, "year")]
    for number, (year, precision) in enumerate(years):
        scan = Scan.objects.create(
            reviewed=True, sha256=f"{9200 + number:064d}", file_name=f"navidad-{year}.png"
        )
        for index in range(3 if number == 2 else 2):  # 1975 has a copy of its first photo
            seed = 300 + number * 2 + min(index, 1)
            image, landmarks, (x, y, w, h) = drawn_face_photo(seed, (720, 1080), (0.4, 0.7), True)
            file_name = f"navidad{year}{index}_00.jpg"
            images.save_photo(image, file_name)
            images.make_thumbnails(file_name)
            photo = Photo.objects.create(
                scan=scan,
                file_name=file_name,
                index=index,
                width=image.shape[1],
                height=image.shape[0],
                date_value=datetime.date(year, 12, 24),
                date_precision=precision,
                phash=dedupe.dhash(image),
                sharpness=scene.compute_sharpness(image),
            )
            PhotoEvent.objects.create(photo=photo, event_type=navidad)
            Face.objects.create(
                photo=photo,
                x=x,
                y=y,
                w=w,
                h=h,
                score=0.95,
                landmarks=landmarks,
                person=rosa if index == 0 else None,
            )


def main():
    if not settings.DEBUG:
        sys.exit("Refusing to seed: set DJANGO_DEBUG=1 and a throw-away DATABASE_URL/DATA_DIR.")
    demo = user("demo", Role.SUPERADMIN, "Demo")
    maria = user("maria", Role.COLLABORATOR, "María")

    inbox = Path(settings.SCANS_INBOX_DIR)
    for directory in (inbox, settings.SCANS_PROCESSED_DIR, settings.THUMBS_DIR):
        Path(directory).mkdir(parents=True, exist_ok=True)
    for seed in range(4):
        path = inbox / f"demo-scan-{seed}.png"
        cv2.imwrite(str(path), synthetic_scan(seed))
        os.utime(path, (0, 0))  # settled
    pipeline.process_inbox()

    dates = [
        (datetime.date(1992, 6, 14), "exact"),
        (datetime.date(1988, 1, 1), "year"),
        (datetime.date(1980, 1, 1), "decade"),
        (None, ""),
    ]
    boda = EventType.objects.get(name="Boda")
    # A wedding needs its two protagonists (docs/spec/events.md).
    couple = [Person.objects.create(display_name=name) for name in ("Luis", "Ana")]
    for index, photo in enumerate(Photo.objects.order_by("pk")):
        date, precision = dates[index % len(dates)]
        Photo.objects.filter(pk=photo.pk).update(date_value=date, date_precision=precision)
        face = Face.objects.create(photo=photo, x=60, y=50, w=90, h=110, score=0.9)
        if index % 3 == 0:
            proposal = voting.create_proposal(
                maria, photo, "face_identity", face=face, person_name="carmen lópez de la vega"
            )
            voting.cast_vote(demo, proposal, 1)
            voting.create_proposal(maria, photo, "event", event_type=boda, event_persons=couple)
        elif index % 3 == 1:
            voting.create_proposal(
                maria,
                photo,
                "face_identity",
                face=face,
                person_name="Un nombre de persona bastante largo para probar desbordes",
            )
    seed_color_modes()
    seed_colorized(maria)
    seed_locations(maria, demo)
    seed_family(maria)
    seed_tree_shape(maria)
    seed_players(maria)
    seed_usage()
    seed_questions(maria, demo)
    rosa = seed_person_video(demo)
    seed_event_video(demo)
    seed_theme_videos(rosa)
    seed_covering_crop(demo)
    seed_several_events(maria, demo)
    seed_old_events()
    seed_music()
    seed_backups(demo)
    seed_complete_photos()
    seed_missed_photo(demo)
    seed_stories(demo, maria)
    seed_life_dates(demo, maria)
    seed_then_now(demo)
    seed_restored(demo)
    seed_paid_ai(demo)
    seed_eye_colors(demo)
    seed_family_site(demo)
    seed_anecdotes(maria)
    seed_anecdote_video()
    seed_same_moment()
    seed_existing_event()
    seed_date_estimate()
    seed_home()
    print(
        f"Seeded {Photo.objects.count()} photos. Users: demo / maria / pablo / lucia, "
        f"password {PASSWORD}"
    )


def tone_wav(seconds=4.0, silence=0.5):
    """A short WAV (a tone between silences) standing for a recorded voice story."""
    import io
    import wave

    rate = 22050
    t = np.arange(int(rate * seconds)) / rate
    voice = (0.3 * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)
    quiet = np.zeros(int(rate * silence), np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(np.concatenate([quiet, voice, quiet]).tobytes())
    return buffer.getvalue()


def seed_restored(demo):
    """Restored versions (docs/spec/restore.md): the colorized sepia photo also restored
    (three versions), a colour photo with a magenta cast and dust restored, and another
    one «Para restaurar» with its suggestion."""
    from catalog.models import PhotoVariant
    from catalog.services import colorize_jobs
    from scanner.services import color, images

    def run(photo, options=None):
        colorize_jobs.enqueue_restore(demo, photo, options)
        colorize_jobs.run_next_restore()

    colorized = PhotoVariant.objects.filter(kind="colorized").order_by("pk").first()
    if colorized is not None:
        run(colorized.photo)
    rng = np.random.default_rng(7)
    used = set(PhotoVariant.objects.values_list("photo_id", flat=True))
    # The synthetic scans are mostly «unknown»: two of them become colour prints.
    faded = list(
        Photo.objects.filter(color_mode__in=[Photo.ColorMode.COLOR, Photo.ColorMode.UNKNOWN])
        .exclude(pk__in=used)
        .order_by("pk")[:2]
    )
    for photo in faded:
        photo.color_mode, photo.color_mode_manual = Photo.ColorMode.COLOR, True
        Photo.objects.filter(pk=photo.pk).update(
            color_mode=photo.color_mode, color_mode_manual=True
        )
        image = cv2.imread(str(images.photo_path(photo.file_name)))
        lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.int16)
        lab[..., 1] += 12  # the magenta of an old print
        lab[..., 2] += 6
        lab[..., 0] = (lab[..., 0] * 0.8 + 35).astype(np.int16)  # washed out
        image = cv2.cvtColor(lab.clip(0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
        height, width = image.shape[:2]
        for _ in range(160):
            x, y = int(rng.integers(5, width - 5)), int(rng.integers(5, height - 5))
            value = 250 if rng.random() < 0.6 else 20
            cv2.circle(image, (x, y), int(rng.integers(1, 3)), (value, value, value), -1)
        cv2.line(image, (width // 5, 10), (width // 2, height - 10), (235, 235, 235), 1)
        images.save_photo(image, photo.file_name)
        images.make_thumbnails(photo.file_name)
        Photo.objects.filter(pk=photo.pk).update(image_version=photo.image_version + 1)
        color.apply(photo, image)
    if faded:
        run(faded[0])
        seed_restored_ai(demo, faded[0])


def seed_restored_ai(demo, restored):
    """Restoring with AI (docs/spec/restore-ai.md): its steps measured when the models are in
    REMOTE_MODELS_DIR (otherwise the mode is not offered), a version «Restaurada con IA»
    with rebuilt faces (the classic one relabelled: the real models take minutes) and a
    photo marked for tonight."""
    from django.utils import timezone

    from catalog.models import ColorizeJob, PhotoVariant, RestoreStepBenchmark
    from scanner.services import restore_ai

    for step, seconds in (("damage", 9.5), ("detail", 290.0), ("faces", 21.0)):
        model = restore_ai.model_for(step)
        if model.available():
            RestoreStepBenchmark.objects.create(
                step=step, model_version=model.version(), seconds=seconds, memory_mb=1850
            )
    PhotoVariant.objects.filter(photo=restored, kind="restored").update(
        engine="ai",
        options={
            "mode": "ai",
            "steps": ["damage", "color", "contrast", "detail", "faces"],
            "detail": "medium",
            "fidelity": 0.7,
            "faces_restored": 2,
            "face_engine": "codeformer",
        },
    )
    used = set(PhotoVariant.objects.values_list("photo_id", flat=True))
    marked = Photo.objects.exclude(pk__in=used).filter(needs_restore=False).order_by("-pk").first()
    if marked is not None:
        ColorizeJob.objects.create(
            photo=marked,
            operation=ColorizeJob.Operation.RESTORE,
            engine="ai",
            options=restore_ai.DEFAULT_OPTIONS,
            requested_by=demo,
            schedule=ColorizeJob.Schedule.NIGHT,
            marked_at=timezone.now(),
        )


def seed_paid_ai(demo):
    """Google's AI (docs/spec/ai-editing-gemini.md) as the worker would describe it with a
    key (the demo has none and never calls Google): its models and prices, some of this
    month's budget spent, a colour version made with it and a photo waiting for tonight.
    A worker started after seeding writes «not configured» over it (it has no key)."""
    from django.utils import timezone

    from catalog.models import AiProviderStatus, AiUsage, ColorizeJob, PhotoVariant
    from catalog.services.colorize_jobs import MONOCHROME

    sizes = {
        "restore": (0.0677, 0.0338),  # 1K, like colorizing
        "colorize": (0.0677, 0.0338),
    }
    prices = {
        "normal": {op: {"now": now, "batch": batch} for op, (now, batch) in sizes.items()},
        "max": {op: {"now": 0.1368, "batch": 0.0684} for op in sizes},
    }
    AiProviderStatus.objects.update_or_create(
        provider="gemini",
        defaults={
            "configured": True,
            "models_info": {"normal": "gemini-3.1-flash-image", "max": "gemini-3-pro-image"},
            "prices": prices,
            "budget": 5.0,
            "checked_at": timezone.now(),
            "check_ok": True,
            "updated_at": timezone.now(),
        },
    )
    AiUsage.objects.create(
        provider="gemini",
        model="gemini-3.1-flash-image",
        operation="restore",
        size="2K",
        batched=True,
        estimated=0.0508,
        real=0.0507,
        status="charged",
    )
    colour = PhotoVariant.objects.filter(kind="colorized").exclude(engine="gemini").first()
    if colour is not None:
        PhotoVariant.objects.create(
            photo=colour.photo,
            kind="colorized",
            engine="gemini",
            image_key=colour.image_key,
            size=colour.size,
            created_by=demo,
            options={
                "mode": "gemini",
                "operation": "colorize",
                "quality": "normal",
                "model": "gemini-3.1-flash-image",
                "hint": "el vestido era azul",
                "cost": 0.0338,
                "batch": True,
                "full_detail": False,
            },
        )
    used = set(PhotoVariant.objects.values_list("photo_id", flat=True)) | set(
        ColorizeJob.objects.values_list("photo_id", flat=True)
    )
    waiting = (
        Photo.objects.exclude(pk__in=used).filter(color_mode__in=MONOCHROME).order_by("pk").first()
    )
    if waiting is not None:
        ColorizeJob.objects.create(
            photo=waiting,
            operation=ColorizeJob.Operation.COLORIZE,
            engine="gemini",
            options={"operation": "colorize", "quality": "normal", "hint": ""},
            requested_by=demo,
            schedule=ColorizeJob.Schedule.NIGHT,
            marked_at=timezone.now(),
        )


def seed_eye_colors(demo):
    """Eye colour (docs/spec/eye-color.md): a reference measured on colour photos, one set
    by hand, one person without photos where the eyes are seen, a coloured version with
    its eyes corrected (and the engine's image kept) and a batch done to review."""
    from catalog.models import EyeFixBatch, EyeFixJob, EyeSample, PersonEyeColor, PhotoVariant
    from catalog.services import eye_colors, variant_storage
    from scanner.services import eye_color

    variant = PhotoVariant.objects.filter(kind=PhotoVariant.Kind.COLORIZED).order_by("pk").first()
    persons = list(Person.objects.filter(is_pet=False).order_by("pk")[:3])
    if variant is None or len(persons) < 3:
        print("No colour version or persons: skipping the eye colour.")
        return
    measured, by_hand, _without = persons
    # Colour photos to measure (the demo scans are mostly monochrome): the last ones.
    colour = list(Photo.objects.exclude(variants__isnull=False).order_by("-pk")[:6])
    Photo.objects.filter(pk__in=[p.pk for p in colour]).update(color_mode=Photo.ColorMode.COLOR)
    for index, photo in enumerate(colour):
        face = Face.objects.create(
            photo=photo, x=40, y=40, w=120, h=140, score=0.9, person=measured
        )
        EyeSample.objects.create(
            face=face,
            person=measured,
            l=95 + index * 3,
            a=139 + index,
            b=150 - index,
            weight=4 + index,
            radius=7 + index,
            taken_on=datetime.date(2010 + index, 5, 1),
            eyes_box=[50, 60, 100, 40],
            image_version=photo.image_version,
        )
    eye_colors.refresh_reference(measured)
    eye_colors.set_manual(by_hand, eye_color.EYE_PRESETS[eye_color.GREEN], demo)

    face = Face.objects.filter(photo=variant.photo).order_by("pk").first()
    face.person = measured
    face.save(update_fields=["person"])
    # The engine's image: the same version a little bluer, so «Ver sin ajustar» shows it.
    image = cv2.imread(str(variant_storage.path(variant.image_key)))
    image[..., 0] = np.clip(image[..., 0].astype(int) + 40, 0, 255).astype(np.uint8)
    data = cv2.imencode(".jpg", image)[1].tobytes()
    raw_key = variant_storage.key_for(data)
    variant_storage.path(raw_key).write_bytes(data)
    ref = PersonEyeColor.objects.get(person=measured)
    entry = {
        "face_id": face.pk,
        "person_id": measured.pk,
        "applied": True,
        "reason": "",
        "delta_e": 18.4,
        "mode": "reference",
        "manual": False,
        "lab": [ref.l, ref.a, ref.b],
    }
    variant.raw_key = raw_key
    variant.options = {**variant.options, "eye_fix": [entry], "eye_fix_version": 1}
    variant.save(update_fields=["raw_key", "options"])

    now = timezone.now()
    batch = EyeFixBatch.objects.create(
        scope={"kind": "all"},
        options={},
        status=EyeFixBatch.Status.DONE,
        total=1,
        done_count=1,
        changed_faces=1,
        created_by=demo,
        created_at=now - datetime.timedelta(hours=2),
        finished_at=now - datetime.timedelta(hours=1),
    )
    EyeFixJob.objects.create(
        variant=variant,
        batch=batch,
        apply_directly=True,
        status=EyeFixJob.Status.APPLIED,
        report={
            "faces": [entry],
            "before_key": raw_key,
            "raw_key": raw_key,
            "after_key": variant.image_key,
        },
        created_by=demo,
        finished_at=now - datetime.timedelta(hours=1),
    )


def seed_family_site(demo):
    """A website for the family (docs/spec/family-sites.md) of Lola's branch: her
    parents and grandmother, her brother Paco with Ana and their children, her daughter
    (not her ex-partner nor anyone's friends), generated right away so the static site can
    be checked too (served from DATA_DIR/export/webs/<slug>/)."""
    from catalog.models import Person
    from catalog.services import family_site_build, family_sites

    seed = Person.objects.filter(display_name="Lola Martín").first()
    if seed is None:
        return
    admin = User.objects.filter(username="demo").first()
    site = family_sites.save(admin, {"name": "Familia de Lola", "seeds": [seed.pk]})
    family_site_build.generate(site)


def seed_then_now(demo):
    """Then and now (docs/spec/then-and-now.md): a photo of today of the first photo, taken
    a little turned and closer, aligned by the worker (or by hand when the synthetic photo
    has too little detail)."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from catalog.models import NowPhoto
    from catalog.services import then_now
    from scanner.services import images

    photo = Photo.objects.order_by("pk").first()
    old = cv2.imread(str(images.photo_path(photo.file_name)))
    height, width = old.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), 6, 1.2)
    today = cv2.warpAffine(old, matrix, (width, height), borderValue=(120, 160, 120))
    today = cv2.convertScaleAbs(today, alpha=1.1, beta=15)  # «today's» light
    ok, data = cv2.imencode(".jpg", today)
    now = then_now.receive(
        demo, photo, SimpleUploadedFile("hoy.jpg", data.tobytes(), content_type="image/jpeg")
    )
    then_now.process_pending()
    now.refresh_from_db()
    if now.alignment == NowPhoto.Alignment.NONE:
        corners = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]
        then_points = [[x * width, y * height] for x, y in corners]
        # Where each old point is in today's photo.
        now_points = [
            [matrix[0][0] * x + matrix[0][1] * y + matrix[0][2],
             matrix[1][0] * x + matrix[1][1] * y + matrix[1][2]]
            for x, y in then_points
        ]  # fmt: skip
        then_now.request_manual(demo, now, then_points, now_points)
        then_now.process_pending()


def seed_life_dates(demo, maria):
    """Life dates (docs/spec/life-dates.md): Carmen's birthday is today (Inicio), Rosa is
    gone, María proposes Luis's birth (open, to vote) and Sonia, born in 2000, is in a photo
    dated earlier («Fechas incoherentes»)."""
    from catalog.services import life_dates

    today = timezone.localdate()
    carmen = Person.objects.filter(display_name__icontains="carmen").first()
    if carmen:
        life_dates.propose(demo, carmen, "birth", "day", 1941, today.month, today.day)
    rosa = Person.objects.filter(display_name="Rosa").first()
    if rosa:
        life_dates.propose(demo, rosa, "birth", "year", 1930)
        life_dates.propose(demo, rosa, "death", "year", 2015)
    luis = Person.objects.filter(display_name="Luis").first()
    if luis:
        life_dates.propose(maria, luis, "birth", "decade", 1955)
    face = (
        Face.objects.filter(
            status=Face.Status.ACTIVE, person__isnull=True, photo__date_value__year__lt=2000
        )
        .select_related("photo")
        .first()
    )
    if face:
        sonia = Person.objects.create(display_name="Sonia")
        life_dates.propose(demo, sonia, "birth", "year", 2000)
        Face.objects.filter(pk=face.pk).update(person=sonia)


ANECDOTES = [
    "Se quedó encerrada en el baño en la boda de la prima y nadie la oía porque la orquesta "
    "no paraba de tocar pasodobles.",
    "En la feria se perdió buscando los churros y apareció dos horas después montado en los "
    "caballitos, tan tranquilo.",
    "Intentó hacer una paella para cuarenta personas y acabó pidiendo bocadillos al bar de "
    "la esquina.",
    "Se subió al tejado a por los higos de la vecina y tuvieron que bajarle los bomberos del "
    "pueblo entre aplausos.",
    "Cantó en la misa del gallo con tanto entusiasmo que el cura le pidió que bajara un poco "
    "el volumen.",
    "Llevó el coche nuevo a la playa y se le quedó atascado en la arena con la marea subiendo.",
    "Confundió la sal con el azúcar en la tarta de cumpleaños y todos se la comieron por "
    "educación.",
    "Ganó el concurso de disfraces vestido de buzón de correos con una carta de verdad dentro.",
    "Se durmió en el tren de vuelta de las vacaciones y se despertó en la última estación, en "
    "otra provincia.",
    "Aprendió a montar en bici con cuarenta años y el primer día se metió en la fuente de la "
    "plaza.",
]
# Their game questions (docs/spec/anecdote-voice-and-question.md), as if the AI had
# proposed them; the last ones stay without one.
ANECDOTE_QUESTIONS = [
    "¿Quién se quedó encerrada en el baño de una boda?",
    "¿Quién se perdió buscando churros en la feria?",
    "¿Quiénes acabaron pidiendo bocadillos para cuarenta?",
    "¿Quién tuvo que bajar del tejado con los bomberos?",
    "¿Quién cantó demasiado alto en la misa del gallo?",
    "¿Quién dejó el coche nuevo atascado en la playa?",
]


def seed_same_moment():
    """Four photos of the same moment (photo-suggestions.md, «Mismo momento»): almost the
    same scene fingerprint, one in «Misceláneo» and two dated 1978, so the event panel shows
    «3 fotos parecen del mismo momento» on the first one."""
    from catalog.models import Scan
    from scanner.services import scene

    misc, _created = EventType.objects.get_or_create(
        name="Misceláneo", defaults={"order": 99, "auto_theme_videos": False}
    )
    EventType.objects.filter(pk=misc.pk).update(is_catch_all=True)
    # A scan of its own, reusing the files of the first demo photos (like seed_many).
    sources = list(Photo.objects.order_by("pk")[:4])
    scan = Scan.objects.create(reviewed=True, sha256=f"{9300:064d}", file_name="bano-1978.png")
    group = [
        Photo.objects.create(
            scan=scan,
            file_name=source.file_name,
            index=index,
            width=source.width,
            height=source.height,
        )
        for index, source in enumerate(sources)
    ]
    rng = np.random.default_rng(1978)
    base = rng.normal(size=scene.SCENE_DIM).astype(np.float32)
    for index, photo in enumerate(group):
        vector = base + rng.normal(scale=0.12, size=scene.SCENE_DIM).astype(np.float32)
        dated = index in (1, 2)
        Photo.objects.filter(pk=photo.pk).update(
            scene_embedding=scene.to_bytes(vector / np.linalg.norm(vector)),
            date_value=datetime.date(1978, 1, 1) if dated else None,
            date_precision="year" if dated else "",
        )
    PhotoEvent.objects.create(photo=group[3], event_type=misc)


def seed_existing_event():
    """«Vacaciones — Hotel Príncipe Sol - Torremolinos» (11 photos of 1992) and photos without
    an event to add to it from the event form: undated ones, one of the same scene, and two of
    1985, which get the notice about the years."""
    from catalog.models import Scan
    from scanner.services import scene

    holidays = EventType.objects.get(name="Vacaciones")
    sources = list(Photo.objects.order_by("pk")[:4])
    scan = Scan.objects.create(reviewed=True, sha256=f"{9500:064d}", file_name="hotel-1992.png")
    base = np.random.default_rng(1992).normal(size=scene.SCENE_DIM).astype(np.float32)
    alike = scene.to_bytes(base / np.linalg.norm(base))
    for index in range(19):
        source = sources[index % len(sources)]
        year = 1992 if index < 11 else 1985 if index > 16 else None
        photo = Photo.objects.create(
            scan=scan,
            file_name=source.file_name,
            index=index,
            width=source.width,
            height=source.height,
            scene_embedding=alike if index in (0, 1, 11) else None,
            date_value=datetime.date(year, 1, 1) if year else None,
            date_precision="year" if year else "",
        )
        if index < 11:
            PhotoEvent.objects.create(
                photo=photo,
                event_type=holidays,
                description="Hotel Príncipe Sol - Torremolinos",
            )


def seed_date_estimate():
    """«¿De cuándo es esta foto?» (photo-date-estimate.md): an undated photo with Mamá (born
    1952), Papá (no birth date) and Sonia Ruiz (born 1976), each in several dated photos
    with fake «looks» (the most alike around 1978), and a dated photo next to it in its scan."""
    from catalog.models import Scan
    from catalog.services import face_look

    sources = list(Photo.objects.order_by("pk")[:6])
    if not sources:
        return
    dim = 384

    def axis(i):
        vector = np.zeros(dim, dtype=np.float32)
        vector[i % dim] = 1
        return vector

    def look(base, similarity, other):
        vector = similarity * axis(base) + np.sqrt(max(0.0, 1 - similarity**2)) * axis(other)
        return face_look.to_bytes(vector)

    people = []
    for name, born in (("Mamá", 1952), ("Papá", None), ("Sonia Ruiz", 1976)):
        person = Person.objects.create(display_name=name)
        if born:
            person.birth_date, person.birth_precision = datetime.date(born, 1, 1), "year"
            person.save()
        people.append(person)
    scan = Scan.objects.create(reviewed=True, sha256=f"{9400:064d}", file_name="date-est.png")
    counter = [0]

    def photo(year=None):
        source = sources[counter[0] % len(sources)]
        made = Photo.objects.create(
            scan=scan,
            file_name=source.file_name,
            index=counter[0] * 10,  # far apart: only the target's neighbour is «al lado»
            width=source.width,
            height=source.height,
        )
        if year:
            Photo.objects.filter(pk=made.pk).update(
                date_value=datetime.date(year, 6, 1), date_precision="year"
            )
        counter[0] += 1
        return made

    def face(where, person, slot, data):
        width, height = where.width, where.height
        Face.objects.create(
            photo=where,
            person=person,
            x=int(width * (0.12 + 0.3 * slot)),
            y=int(height * 0.25),
            w=int(width * 0.16),
            h=int(height * 0.2),
            score=0.95,
            look_embedding=data,
        )

    target = photo()
    for slot, person in enumerate(people):
        face(target, person, slot, look(slot * 100, 1.0, 0))
    refs = {
        0: [(1978, 0.9), (1979, 0.82), (1977, 0.75), (1990, 0.4), (1965, 0.35), (1984, 0.38)],
        1: [(1978, 0.86), (1980, 0.7), (1974, 0.5), (1995, 0.33)],
        2: [(1978, 0.92), (1979, 0.8), (1985, 0.45), (1996, 0.32)],
    }
    other = 1
    for slot, rows in refs.items():
        for year, similarity in rows:
            face(photo(year), people[slot], 1, look(slot * 100, similarity, slot * 100 + other))
            other += 1
    neighbour = Photo.objects.create(
        scan=scan,
        file_name=sources[1].file_name,
        index=target.index + 1,
        width=sources[1].width,
        height=sources[1].height,
    )
    Photo.objects.filter(pk=neighbour.pk).update(
        date_value=datetime.date(1978, 8, 1), date_precision="year"
    )


def seed_home():
    """Inicio (docs/spec/home.md): a catalogued photo taken on this day years ago (the
    «Recuerdo del día»), and faces without a name that look alike (fake fingerprints)."""
    import datetime

    import numpy as np
    from django.utils import timezone

    from catalog.services import home
    from scanner.services.embeddings import to_bytes

    today = timezone.localdate()
    known = Face.objects.filter(person__isnull=False, status=Face.Status.ACTIVE)
    photo = (
        Photo.objects.visible()
        .filter(status=Photo.Status.CATALOGED, faces__in=known)
        .order_by("pk")
        .first()
    )
    if photo is not None:
        photo.date_value = datetime.date(1979, today.month, min(today.day, 28))
        photo.date_precision = Photo.DatePrecision.EXACT
        photo.save(update_fields=["date_value", "date_precision"])
    rng = np.random.default_rng(7)
    base = rng.normal(size=128).astype(np.float32)
    unnamed = Face.objects.filter(person__isnull=True, status=Face.Status.ACTIVE).order_by("pk")
    for face in unnamed[:5]:
        vector = base + rng.normal(scale=0.05, size=128).astype(np.float32)
        Face.objects.filter(pk=face.pk).update(embedding=to_bytes(vector))
    home.refresh_unnamed_groups()


def seed_anecdotes(maria):
    """Ten anecdotes by María (docs/spec/anecdotes.md): the «Anécdotas» quiz is playable
    for everyone else; one of them has two protagonists."""
    from catalog.services import anecdotes

    people = list(Person.objects.active().filter(is_provisional=False, is_pet=False)[:10])
    if len(people) < 4:
        return
    for index, text in enumerate(ANECDOTES):
        group = [people[index % len(people)]]
        if index == 2:
            group.append(people[(index + 1) % len(people)])
        values = anecdotes.clean([p.pk for p in group], text, era_year=1970 + index * 3)
        anecdote = anecdotes.create(maria, **values)
        if index < len(ANECDOTE_QUESTIONS):
            from catalog.services import anecdote_question

            Anecdote.objects.filter(pk=anecdote.pk).update(
                question=ANECDOTE_QUESTIONS[index],
                question_status=Anecdote.QuestionStatus.READY,
                question_text_hash=anecdote_question.text_hash(anecdote.text),
            )


def seed_anecdote_video():
    """The first anecdote, narrated and with a riddle video made without music
    (docs/spec/anecdote-videos.md, 3.5): its author and the administrators see why, on
    its page and in the ⋮ menu of Galería → Anécdotas."""
    from videos.models import VideoJob
    from videos.services import storage
    from videos.services.sources import anecdote as video_source

    chosen = None
    for anecdote in Anecdote.objects.exclude(question="").order_by("pk"):
        words = [
            {"w": word, "s": round(0.4 + i * 0.4, 2), "e": round(0.7 + i * 0.4, 2)}
            for i, word in enumerate(anecdote.text.split()[:40])
        ]
        Anecdote.objects.filter(pk=anecdote.pk).update(
            narration_key="stories/demo-narration.m4a",
            narration_seconds=round(0.8 + len(words) * 0.4, 1),
            narration_status=Anecdote.NarrationStatus.READY,
            narration_words=words,
            narration_transcript=" ".join(w["w"] for w in words),
        )
        anecdote.refresh_from_db()
        if video_source.missing(anecdote) == video_source.NO_PHOTO and anecdote.era_year:
            # The demo photos are not of the anecdotes' years: any year will do.
            Anecdote.objects.filter(pk=anecdote.pk).update(era_year=None)
            anecdote.refresh_from_db()
        if not video_source.missing(anecdote):  # a photo of its protagonists: «Rehacer»
            chosen = anecdote
            break
    anecdote = chosen or Anecdote.objects.exclude(question="").order_by("pk").first()
    if anecdote is None:
        return
    video_key, thumbnail_key = storage.new_keys()
    cover = np.full((360, 640, 3), (60, 40, 30), np.uint8)
    cv2.putText(cover, "?", (290, 230), cv2.FONT_HERSHEY_SIMPLEX, 4, (255, 255, 255), 8)
    target = storage.path(thumbnail_key)
    target.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(target), cover)
    job = VideoJob.objects.create(
        source_type=VideoJob.SourceType.ANECDOTE,
        style=VideoJob.Style.ANECDOTE,
        anecdote=anecdote,
        title=anecdote.question,
        status=VideoJob.Status.DONE,
        progress=100,
        video_key=video_key,
        thumbnail_key=thumbnail_key,
        duration_seconds=38.0,
        finished_at=timezone.now(),
        notice="No hay canciones en las playlists: el vídeo se generó sin música.",
        options={"format": "landscape", "pause": 5, "reveal_at": 26.0},
    )
    Anecdote.objects.filter(pk=anecdote.pk).update(video=job, mood="divertido", mood_text_hash="x")
    seed_far_from_told(exclude=anecdote.pk)


def seed_far_from_told(exclude):
    """A narrated anecdote whose text is far from what was told, with the protagonist's
    name misheard: «Usar lo que contaste como texto» (anecdote-videos.md, 1.3)."""
    from catalog.services import narration

    anecdote = (
        Anecdote.objects.filter(narration_status=Anecdote.NarrationStatus.READY)
        .exclude(pk=exclude)
        .order_by("-pk")
        .first()
    )
    if anecdote is None or not anecdote.protagonists.exists():
        return
    first = anecdote.protagonists.first().display_name.split()[0]
    misheard = first[:-1] + ("b" if first[-1] != "b" else "c")
    told = (
        f"Pues aquel verano {misheard} cogió la escalera del abuelo y se fue derecho al "
        "tejado del corral porque decía que lo mejor estaba arriba y claro, se quedó allí "
        "sentado hasta que vino la tía a buscarlo"
    )
    words = [
        {"w": word, "s": round(0.4 + i * 0.4, 2), "e": round(0.7 + i * 0.4, 2)}
        for i, word in enumerate(told.split())
    ]
    Anecdote.objects.filter(pk=anecdote.pk).update(
        narration_words=words,
        narration_transcript=told,
        narration_text_hash=narration.text_hash(anecdote.text),
    )


def seed_stories(demo, maria):
    """Voice stories (docs/spec/voice-stories.md): a recorded one told by the grandmother,
    a written one and one recorded by Demo, on the first complete photo. Without ffmpeg they
    stay «Preparando el audio…» until the worker job runs (stories.process_pending)."""
    import shutil

    from django.core.files.uploadedfile import SimpleUploadedFile

    from catalog.services import stories

    photo = Photo.objects.order_by("pk").first()
    carmen = Person.objects.filter(display_name__icontains="carmen").first()
    stories.create(
        maria,
        photo,
        audio=SimpleUploadedFile("abuela.wav", tone_wav(6), content_type="audio/wav"),
        text="El día que se rompió el coche volviendo de la Feria.",
        told_by=carmen,
    )
    stories.create(
        demo,
        photo,
        text=(
            "Esa tarde llovió tanto que nos refugiamos en la caseta de los primos y acabamos "
            "cantando sevillanas hasta las tantas. La abuela no paraba de reír."
        ),
    )
    stories.create(
        demo, photo, audio=SimpleUploadedFile("demo.wav", tone_wav(3), content_type="audio/wav")
    )
    if shutil.which("ffmpeg"):
        stories.process_pending()


def seed_missed_photo(demo):
    """A scan of four photos where the detection «missed» one (docs/spec/scanner.md, «Añadir
    una foto a mano»): it is in the review queue and its last photo is gone."""
    from catalog.models import Scan
    from scanner.services import images

    path = Path(settings.SCANS_INBOX_DIR) / "demo-scan-missed.png"
    cv2.imwrite(str(path), synthetic_scan(99))
    os.utime(path, (0, 0))
    (scan,) = pipeline.process_inbox()
    lost = scan.photos.order_by("-index").first()
    images.delete_photo_files(lost.file_name)
    lost.delete()
    Scan.objects.filter(pk=scan.pk).update(
        needs_review=True, reviewed=False, review_reasons=[{"code": "photo_count", "count": 3}]
    )


def seed_complete_photos():
    """Complete photos, which open in the immersive view (docs/spec/screens.md, «Modo
    vista»): the one with a colour version and another one, catalogued with nothing open."""
    from catalog.models import Location, PhotoVariant, Proposal, Question
    from catalog.services.names import name_key

    colorized = PhotoVariant.objects.values_list("photo_id", flat=True).order_by("pk").first()
    plain = (
        Photo.objects.visible()
        .exclude(pk=colorized)
        .order_by("-pk")
        .values_list("pk", flat=True)
        .first()
    )
    vacaciones = EventType.objects.get(name="Vacaciones")
    carmen = Person.objects.filter(display_name__icontains="carmen").first()
    home, _created = Location.objects.get_or_create(
        name_key=name_key("Playa de Levante"),
        defaults={"name": "Playa de Levante", "locality": "Benidorm"},
    )
    for photo in Photo.objects.filter(pk__in=[pk for pk in (colorized, plain) if pk]):
        Proposal.objects.filter(photo=photo).delete()
        Question.objects.filter(photo=photo).delete()
        PhotoEvent.objects.filter(photo=photo).delete()
        photo.faces.filter(status=Face.Status.PROPOSED).delete()
        photo.faces.update(person=carmen or Person.objects.create(display_name="Carmen"))
        PhotoEvent.objects.create(
            photo=photo, event_type=vacaciones, description="Vacaciones en Benidorm"
        )
        Photo.objects.filter(pk=photo.pk).update(
            status=Photo.Status.CATALOGED,
            date_value=datetime.date(1985, 6, 12),
            date_precision=Photo.DatePrecision.EXACT,
            location=home,
        )


def seed_covering_crop(demo):
    """A crop widened over the next photo of its scan, as when the detection splits one
    print in two: the photo view suggests deleting the covered one (scanner.md)."""
    from catalog.models import Scan
    from scanner.services import recrop

    scan = Scan.objects.filter(photos__crop_rect__has_key="w").order_by("-pk").first()
    top = sorted(scan.photos.order_by("pk")[:4], key=lambda p: p.crop_rect["cy"])[:2]
    left, right = sorted(top, key=lambda p: p.crop_rect["cx"])
    corners = [
        recrop.scan_to_view(left.crop_rect, recrop.inset(left), left.rotation, x, y)
        for x, y in recrop.rect_quad(right.crop_rect, recrop.inset(right))
    ]
    xs, ys = [x for x, _ in corners], [y for _, y in corners]
    box = (0, min(0, *ys), max(xs), max(left.height, *ys))
    recrop.request_crop(demo, left, box, left.crop_rect["angle"])
    recrop.apply_pending_crops()  # no worker in the demo


def seed_several_events(maria, demo):
    """Photos with more than one event (docs/spec/multiple-events.md): holidays that were
    also a birthday, a joint birthday party, and an open proposal to add one more."""
    from catalog.services import photo_events

    vacaciones = EventType.objects.get(name="Vacaciones")
    cumple = EventType.objects.get(name="Cumpleaños")
    ana, luis = (Person.objects.create(display_name=name, honorific="") for name in ("Ana", "Luis"))
    free = [p for p in Photo.objects.visible().order_by("-pk") if not photo_events.events_of(p)]
    holidays, party = free[:3], free[3]
    for photo in holidays:
        for event_type, persons, description in (
            (vacaciones, None, "Vacaciones en Benidorm"),
            (cumple, [ana], ""),
        ):
            voting.create_proposal(
                demo,
                photo,
                "event",
                event_type=event_type,
                event_persons=persons,
                value={"description": description},
            )
    for persons in ([ana], [luis]):
        voting.create_proposal(demo, party, "event", event_type=cumple, event_persons=persons)
    # Someone thinks it was also a holiday: an «add» waiting for votes.
    voting.create_proposal(
        maria,
        party,
        "event",
        event_type=vacaciones,
        value={"description": "Vacaciones en Benidorm"},
    )


def seed_old_events():
    """Birthdays catalogued before events had protagonists (docs/spec/events.md): one the
    family recognises («la Tita Pepa»), one with two Marías and one nobody can tell."""
    from catalog.services import photo_events

    cumple = EventType.objects.get(name="Cumpleaños")
    Person.objects.create(display_name="Pepa", honorific="Tita")
    for _ in range(2):
        Person.objects.create(display_name="María")
    free = [p for p in Photo.objects.visible().order_by("pk") if not photo_events.events_of(p)]
    for photos, description in (
        (free[:2], "Cumpleaños de la Tita Pepa"),
        (free[2:3], "Cumpleaños de María"),
        (free[3:4], "Cumpleaños de la abuela"),
    ):
        for photo in photos:
            PhotoEvent.objects.create(photo=photo, event_type=cumple, description=description)


def seed_music():
    """Administración → Música (docs/spec/music-tags.md): songs in every state and a preview
    waiting for confirmation (no Navidrome nor Jamendo in the demo)."""
    from videos.models import ImportedSong, MusicImport, MusicTag, MusicTagAssignment

    tags = {tag.name: tag for tag in MusicTag.objects.all()}
    by = "http://creativecommons.org/licenses/by-sa/3.0/"
    rows = [
        ("Amanecer en la playa", "Lumen Trío", 214, ImportedSong.Status.READY, ["Chill out"]),
        (
            "Feliz feliz en tu día",
            "Coro Alegría",
            168,
            ImportedSong.Status.READY,
            ["Alegre", "Festivo"],
        ),
        (
            "Noche de paz (instrumental)",
            "Campanas del Norte",
            245,
            ImportedSong.Status.WAITING,
            ["Navidad"],
        ),
        (
            "Un nombre de canción larguísimo para probar desbordes en la lista",
            "Artista con nombre también muy largo",
            301,
            ImportedSong.Status.FAILED,
            ["Emotivo"],
        ),
    ]
    for index, (title, artist, seconds, status, names) in enumerate(rows):
        song = ImportedSong.objects.create(
            jamendo_id=str(900 + index),
            navidrome_id=f"demo{index}" if status == ImportedSong.Status.READY else "",
            title=title,
            artist=artist,
            duration=seconds,
            license_url=by,
            license_name="CC BY-SA 3.0",
            path=f"Jamendo/{artist}/{artist} - {title} [{900 + index}].mp3",
            size=seconds * 32_000,
            status=status,
            error="No apareció en Navidrome." if status == ImportedSong.Status.FAILED else "",
        )
        for name in names:
            MusicTagAssignment.objects.create(song=song, tag=tags[name])
    batch = MusicImport.objects.create()
    for index, (title, name) in enumerate(
        [("Sevillanas del alba", "Sevillanas"), ("Fiesta mayor", "Festivo")]
    ):
        song = ImportedSong.objects.create(
            jamendo_id=str(950 + index),
            batch=batch,
            title=title,
            artist="Grupo Rociero",
            duration=190,
            license_url=by,
            license_name="CC BY-SA 3.0",
            estimated_bytes=190 * 40_000,
            page_url=f"https://www.jamendo.com/track/{950 + index}",
        )
        MusicTagAssignment.objects.create(song=song, tag=tags[name])


def seed_backups(demo):
    """«Archivo y copias» card (remote-backup.md): a good night, then a failed upload,
    and a connection test that found a revoked token."""
    from exporter.models import BackupRequest, BackupRun

    now = timezone.now()
    for days, remote_status, error in (
        (2, BackupRun.Result.OK, ""),
        (1, BackupRun.Result.OK, ""),
        (0, BackupRun.Result.FAILED, 'Get "https://www.googleapis.com/drive/v3/files": dial tcp'),
    ):
        stamp = timezone.localtime(now - datetime.timedelta(days=days))
        BackupRun.objects.create(
            created_at=stamp,
            file_name=f"phototag-{stamp:%Y%m%d}-030000.dump",
            size=48_300_000 + days,
            remote="gdrive:PhotoTag/backups",
            remote_count=2,
            remote_status=remote_status,
            attempts=2 if error else 1,
            error=error,
        )
    BackupRequest.objects.create(
        kind=BackupRequest.Kind.CHECK,
        status=BackupRequest.Status.FAILED,
        requested_by=demo,
        finished_at=now,
        message="El token de Google ha caducado o se ha revocado: repite la autorización "
        "(guía de despliegue, sección 9).",
    )
    seed_archive(now)


def seed_archive(now):
    """«Archivo y copias» card (drive-storage.md): the mount with uploads waiting, an account
    at 87 %, last night's copy to the disks, the weekly check and an active alert. Shown in
    full when the demo runs with STORAGE_ENABLED=1."""
    from exporter.models import LocalCopyRun, StorageCheckRun, StorageStatus
    from exporter.services import storage_alerts

    StorageStatus.objects.update_or_create(
        pk=1,
        defaults={
            "checked_at": now - datetime.timedelta(minutes=3),
            "mounted": True,
            "rc_ok": True,
            "uploads_pending": 3,
            "pending_since": now - datetime.timedelta(minutes=2),
            "cache_used": 9_800_000_000,
            "cache_max": 25 * 1024**3,
            "ssd_used": 61_000_000_000,
            "ssd_total": 240_000_000_000,
            "account_checked_at": now - datetime.timedelta(minutes=20),
            "account_used": 13_100_000_000,
            "account_total": 15 * 1024**3,
            "local_copy_enabled": True,
        },
    )
    started = timezone.localtime(now).replace(hour=4, minute=0, second=0)
    LocalCopyRun.objects.create(
        started_at=started,
        finished_at=started + datetime.timedelta(minutes=2),
        status=LocalCopyRun.Status.OK,
        files=37,
        bytes=184_000_000,
    )
    StorageCheckRun.objects.create(
        kind=StorageCheckRun.Kind.CRYPTCHECK,
        started_at=now - datetime.timedelta(days=2),
        ok=True,
        checked=4182,
    )
    StorageCheckRun.objects.create(
        kind=StorageCheckRun.Kind.RESTORE,
        started_at=now - datetime.timedelta(days=9),
        ok=True,
        checked=21,
    )
    storage_alerts.raise_alert(storage_alerts.ACCOUNT_80)


def seed_color_modes():
    """Monochrome photos (docs/spec/colorize.md): label, correction sheet, gallery filter."""
    modes = [Photo.ColorMode.SEPIA, Photo.ColorMode.GRAYSCALE, Photo.ColorMode.TINTED]
    for index, photo in enumerate(Photo.objects.order_by("pk")[: len(modes) + 1]):
        mode = modes[index] if index < len(modes) else Photo.ColorMode.SEPIA
        manual = index == len(modes)  # one corrected by hand
        Photo.objects.filter(pk=photo.pk).update(color_mode=mode, color_mode_manual=manual)


def seed_colorized(maria):
    """A colour version made with the real model (sepia photo), a queued one (black and
    white) and a tinted photo left with «Generar versión en color» (colorize.md 4.1)."""
    from catalog.services import colorize_jobs
    from scanner.services import colorize

    if not colorize.available_engines():
        print("No colorization model: skipping the colour versions.")
        return
    from catalog.services import colorize_engines

    # The engines measured here, as the worker does (docs/spec/colorize-engines.md).
    colorize_engines.measure_pending()
    sepia = Photo.objects.filter(color_mode=Photo.ColorMode.SEPIA).order_by("pk").first()
    colorize_jobs.enqueue(maria, sepia)
    colorize_jobs.run_next()
    if colorize.Zhang2017.available():  # a second style, «Guiado» with two hints
        demo = User.objects.get(username="demo")
        hints = [
            colorize.hint_from_hex(0.3, 0.4, "#1565c0"),
            colorize.hint_from_hex(0.7, 0.6, "#c62828"),
        ]
        colorize_jobs.enqueue(demo, sepia, engine="zhang2017", hints=hints)
        colorize_jobs.run_next()
    grey = Photo.objects.filter(color_mode=Photo.ColorMode.GRAYSCALE).order_by("pk").first()
    colorize_jobs.enqueue(maria, grey)  # stays queued: no worker runs in the demo
    seed_colorize_batch()


def seed_colorize_batch():
    """A batch half done (Administration → Coloreado): a few more monochrome photos, two
    colorized with the real model and the rest still waiting (colorize.md 4.3)."""
    from accounts.models import User
    from catalog.services import colorize_batches, colorize_jobs

    extra = list(Photo.objects.order_by("pk")[4:10])  # after those of seed_color_modes()
    Photo.objects.filter(pk__in=[p.pk for p in extra]).update(color_mode=Photo.ColorMode.SEPIA)
    demo = User.objects.get(username="demo")
    try:
        colorize_batches.create(
            demo, Photo.objects.filter(pk__in=[p.pk for p in extra]), "Navidad 1985"
        )
    except colorize_jobs.ColorizeError as exc:  # the demo goes on without the batch
        print(f"Colorize batch skipped: {exc}")
        return
    colorize_jobs.run_next()  # runs maria's queued job first, then feeds the batch
    colorize_jobs.run_next()
    colorize_jobs.run_next()


def seed_locations(maria, demo):
    """Accepted and open locations (photo panel, gallery filter, admin screen)."""
    places = ["Casa de los abuelos", "Playa de Bolonia", "Casa de Los Tarantos"]
    for index, photo in enumerate(Photo.objects.order_by("pk")[:9]):
        proposal = voting.create_proposal(
            maria, photo, "location", location_name=places[index % len(places)]
        )
        if index % 3 != 2:
            try:
                voting.cast_vote(demo, proposal, 1)
            except Exception:  # an identical proposal was already accepted
                continue
    seed_map(demo)
    seed_quiz_locations(maria, demo)


def seed_quiz_locations(maria, demo):
    """Four more accepted places, one in the same town as «Casa de los abuelos», for the
    remaining photos: enough for the «¿Dónde es?» quiz (spec 5.14) and for the gallery's
    place search («gand» → «Playa de Gandía», gallery-filters-desktop-redesign.md 8)."""
    from catalog.models import Location
    from catalog.services import catalog_review
    from catalog.services import locations as location_service
    from catalog.services.names import name_key

    points = {
        "Ermita de Gerena": (37.5262, -6.1563, "Gerena"),
        "Puerto de Tarifa": (36.0094, -5.6053, "Tarifa"),
        "Plaza de España": (37.3772, -5.9869, "Sevilla"),
        "Playa de Gandía": (38.9967, -0.1626, "Gandia"),
    }
    names = list(points)
    for index, photo in enumerate(Photo.objects.order_by("pk")[9:16]):
        try:
            proposal = voting.create_proposal(
                maria, photo, "location", location_name=names[index % len(names)]
            )
            voting.cast_vote(demo, proposal, 1)
        except Exception:  # already there from a previous run
            continue
    for name, (lat, lng, locality) in points.items():
        location = Location.objects.filter(name_key=name_key(name)).first()
        if location is None:
            continue
        if location.is_provisional:
            catalog_review.accept(demo, location, locality=locality)
        location_service.place_location(demo, location, lat, lng, locality)
    # Those photos are still in review: give some visible ones a place directly, so the
    # gallery's «Ubicación» has places with photos to count and search.
    places = [Location.objects.filter(name_key=name_key(name)).first() for name in names]
    unplaced = Photo.objects.visible().filter(location=None).order_by("pk")
    for index, photo in enumerate(unplaced[: 3 * len(names)]):
        place = places[index % len(places)]
        if place is not None:
            Photo.objects.filter(pk=photo.pk).update(location=place)


def seed_map(demo):
    """Two places accepted and on the map (spec 5.15); «Casa de Los Tarantos» stays in
    review, without a point, to show both cases."""
    from catalog.models import Location
    from catalog.services import catalog_review
    from catalog.services import locations as location_service
    from catalog.services.names import name_key

    points = {
        "Casa de los abuelos": (37.5286, -6.1585, "Gerena"),
        "Playa de Bolonia": (36.0886, -5.7742, "Tarifa"),
    }
    for name, (lat, lng, locality) in points.items():
        location = Location.objects.filter(name_key=name_key(name)).first()
        if location is None:
            continue
        if location.is_provisional:
            catalog_review.accept(demo, location, locality=locality)
        location_service.place_location(demo, location, lat, lng, locality)


def seed_family(maria):
    """Four generations with partners, an ex-partner, a stepson, two who raised someone,
    honorifics, nicknames and friends."""
    from catalog.models import Person
    from catalog.services import person_details, relationships, voting

    def person(name):
        found = voting.resolve_person(name, maria)
        Person.objects.filter(pk=found.pk).update(is_provisional=False)
        return Person.objects.get(pk=found.pk)

    carmen = person("Carmen López de la Vega")
    pepe = person("José Martín")
    paco, lola, ana = person("Paco Martín"), person("Lola Martín"), person("Ana Ruiz")
    luis, marta, sofia = person("Luis Martín"), person("Marta Martín"), person("Sofía Martín")
    bisabuela = person("Rosario Vega")
    steps = [
        (carmen, "partner", pepe),
        (carmen, "child", paco),
        (pepe, "child", paco),
        (carmen, "child", lola),
        (pepe, "child", lola),
        (paco, "partner", ana),
        (paco, "child", luis),
        (ana, "child", luis),
        (paco, "child", marta),
        (lola, "child", sofia),
        (carmen, "parent", bisabuela),
        (lola, "ex_partner", person("Andrés Gil")),
        (paco, "friend", person("Manolo Pérez")),
        (paco, "compadre", person("Manolo Pérez")),
        (luis, "classmate", person("Jorge Díaz")),
        # Step relationships and who raised someone (family-tree.md): Lola's new partner
        # has a son from before (her stepson, Sofía's stepbrother); Carmen's single sister
        # raised her nephew Paco; a friend of Carmen raised her daughter Lola.
        (lola, "partner", person("Ramón Ortiz")),
        (person("Ramón Ortiz"), "child", person("Daniel Ortiz")),
        (bisabuela, "child", person("Pilar Vega")),
        (paco, "guardian", person("Pilar Vega")),
        (carmen, "friend", person("Engracia Soto")),
        (lola, "guardian", person("Engracia Soto")),
    ]
    for subject, role, other in steps:
        try:
            relationships.add(maria, subject, role, other=other)
        except Exception:  # already there from a previous run
            continue
    relationships.add(maria, marta, "activity_mate", other=sofia, activity="Natación")
    # The demo user is Luis in the album, so the tree starts with him.
    Person.objects.filter(pk=luis.pk).update(user=User.objects.get(username="demo"))
    person_details.set_honorific(maria, paco, "Tito")
    person_details.set_honorific(maria, carmen, "Abuela")
    for target, text, emoji in (
        (paco, "Pico pata", "🐦🦶"),
        (paco, "Pico Paco", ""),
        (luis, "Er Canijo", "🤏"),
    ):
        try:
            person_details.add_nickname(maria, target, text, emoji)
        except Exception:
            continue
    seed_quiz(maria, [carmen, pepe, paco, lola, ana, luis, marta, sofia, bisabuela])
    # A pet (spec 5.16): Luis's dog, with a face of its own.
    curro = person("Curro")
    person_details.set_pet(maria, curro, True)
    photo = Photo.objects.order_by("pk").last()
    Face.objects.create(photo=photo, x=400, y=300, w=90, h=80, score=0.9, person=curro)
    try:
        relationships.add(maria, luis, "pet", other=curro)
    except Exception:  # already there from a previous run
        pass


def seed_tree_shape(maria):
    """A family with the shape of the real tree that broke (family-tree.md), anonymised as
    «Árbol P1»…«Árbol P40», the same as tests/catalog/test_tree_golden.py. Its focus is
    «Árbol P14»: /tree/?person=<pk>, with and without «Parejas sin hijos»."""
    from catalog.models import Person
    from catalog.services import kinship, relationships

    people = {}

    def person(n):
        if n not in people:
            people[n], _ = Person.objects.get_or_create(
                display_name=f"Árbol P{n}", defaults={"is_provisional": False}
            )
        return people[n]

    rows = [(1, 2, "partner"), (1, 20, "friend"), (20, 4, "guardian")]
    rows += [(1, c, "parent") for c in (3, 4, 5)] + [(2, 5, "parent")]
    rows += [(6, c, "parent") for c in (7, 8, 9, 10)]
    couples = {
        (5, 7): (14, 15),
        (8, 11): (16, 17),
        (9, 12): (18,),
        (10, 13): (19,),
        (3, 21): (22,),
        (4, 23): (24, 25),
        (14, 26): (27,),
        (16, 29): (30, 31),
        (17, 35): (36,),
        (24, 38): (39,),
    }
    for (a, b), children in couples.items():
        rows.append((a, b, "ex_partner" if (a, b) in {(10, 13), (17, 35)} else "partner"))
        rows += [(parent, c, "parent") for parent in (a, b) for c in children]
    rows += [(15, 28, "partner"), (18, 32, "partner"), (22, 37, "partner"), (25, 40, "partner")]
    rows += [(26, 34, "parent")]  # P34: P26's son from before, P14's stepson (deduced)
    for a, b, role in rows:
        upper = role in kinship.ROLES and kinship.ROLES[role][1]
        # «a is <role> of b»: b is the subject of an upper role, a of a symmetric one.
        subject, other = (person(b), person(a)) if upper else (person(a), person(b))
        try:
            relationships.add(maria, subject, role, other=other)
        except Exception:  # already there from a previous run
            continue
    print(f"Tree shape: /tree/?person={person(14).pk}")


def seed_quiz(maria, family):
    """Enough accepted data for the family quizzes (spec 5.14): an identified face of 12
    people and a nickname with an emoji for each of them."""
    from catalog.models import Person
    from catalog.services import person_details

    people = family + [
        Person.objects.get_or_create(display_name=name, defaults={"created_by": maria})[0]
        for name in ("Andrés Gil", "Manolo Pérez", "Jorge Díaz")
    ]
    nicknames = [
        "La Yaya", "El Abuelo Pepe", "Pico", "La Lola", "Anita", "El Peque",
        "Martita", "Sofi", "La Bisa", "Andresito", "Manolete", "Jorgito",
    ]  # fmt: skip
    emojis = ["👵", "🧔", "🐦", "💃", "🌸", "🧸", "📚", "🎨", "🕰️", "⚽", "🎸", "🚲"]
    photos = list(Photo.objects.order_by("pk"))
    for index, (person, nickname) in enumerate(zip(people, nicknames, strict=True)):
        Person.objects.filter(pk=person.pk).update(is_provisional=False)
        photo = photos[index % len(photos)]
        Face.objects.create(
            photo=photo, x=220 + 10 * index, y=60, w=80, h=100, score=0.9, person=person
        )
        try:
            person_details.add_nickname(maria, person, nickname, emojis[index])
        except Exception:  # already there from a previous run
            continue


def seed_questions(maria, demo):
    """Two questions (spec 5.17): one about a face to the demo user, already answered by
    Pablo, and one about the date for everyone."""
    from catalog.services import questions

    pablo = User.objects.filter(username="pablo").first()
    photos = list(Photo.objects.order_by("pk")[:2])
    face = photos[0].faces.order_by("x").first()
    if face is not None:
        about_face = questions.ask(
            maria, photos[0], "face", "¿Alguien sabe quién es? Me suena de la boda.", face=face,
            recipients=[demo],
        )  # fmt: skip
        if pablo:
            questions.answer(pablo, about_face, "Creo que es un primo de la abuela Carmen.")
    questions.ask(maria, photos[-1], "date", "¿Es del verano del 92 o del 93?")


def seed_players(maria):
    """Two more collaborators who vote, so the ranking and levels have something to show."""
    from catalog.models import Proposal
    from gamification.services import scoring

    pablo = user("pablo", Role.COLLABORATOR, "Pablo")
    lucia = user("lucia", Role.COLLABORATOR, "Lucía")
    # Lucía has seen nothing of what's new: ui_check.mjs checks its window with her.
    User.objects.filter(pk=lucia.pk).update(whats_new_seen=0)
    for index, proposal in enumerate(Proposal.objects.filter(status=Proposal.Status.OPEN)):
        voter = pablo if index % 2 else lucia
        try:
            voting.cast_vote(voter, proposal, 1)
        except Exception:  # closed meanwhile by a previous vote
            continue
    scoring.rebuild()


def seed_usage():
    """Feature usage of the last 120 days (docs/spec/feature-usage.md): the panel has
    something to show, and Pablo gets «¿Has probado …?» in Inicio."""
    import random

    from django.utils import timezone

    from catalog.models import FeatureUsage, UsageQuestion
    from phototag import features, whats_new

    rng = random.Random(7)
    today = timezone.localdate()
    people = list(User.objects.filter(role=Role.COLLABORATOR, is_active=True))
    popular = ["gallery", "photo_cataloging", "home", "people", "quiz", "photo_view", "versions"]
    some = ["family_tree", "map", "anecdotes", "videos", "then_now", "share_download"]
    FeatureUsage.objects.all().delete()
    UsageQuestion.objects.all().delete()
    rows = []
    for person in people:
        pablo = person.username == "pablo"
        mine = popular + ([] if pablo else rng.sample(some, 3))
        for back in range(120):
            if rng.random() > (0.35 if pablo else 0.5):
                continue
            day = today - datetime.timedelta(days=back)
            for key in rng.sample(mine, min(len(mine), rng.randint(1, 4))):
                moment = timezone.make_aware(datetime.datetime.combine(day, datetime.time(19)))
                count = rng.randint(1, 12)
                rows.append(
                    FeatureUsage(
                        user=person,
                        feature=key,
                        day=day,
                        count=count,
                        first_at=moment,
                        last_at=moment,
                    )
                )
    FeatureUsage.objects.bulk_create(rows, ignore_conflicts=True)
    User.objects.filter(role=Role.COLLABORATOR).update(
        date_joined=timezone.now() - datetime.timedelta(days=150)
    )
    User.objects.filter(username="pablo").update(whats_new_seen=whats_new.latest_seq())
    lucia = User.objects.filter(username="lucia").first()
    if lucia:
        UsageQuestion.objects.create(
            user=lucia,
            feature="map",
            answer="other",
            text="No sabía qué buscar en el mapa",
            answered_at=timezone.now(),
        )
    print(
        f"Feature usage: {len(rows)} rows, {len(people)} collaborators, "
        f"{len(features.entries())} features."
    )


def seed_many(count):
    """Extra photo rows reusing the demo files, spread over 60 years (gallery at scale)."""
    import random

    from catalog.models import Scan

    sources = list(Photo.objects.order_by("pk")[:16])
    scan = Scan.objects.create(reviewed=True, sha256=f"{count:064d}", file_name=f"many-{count}.png")
    rng = random.Random(count)
    batch = []
    for index in range(count):
        source = sources[index % len(sources)]
        undated = rng.random() < 0.1
        date = None if undated else datetime.date(rng.randint(1950, 2010), rng.randint(1, 12), 1)
        batch.append(
            Photo(
                scan=scan,
                file_name=source.file_name,
                index=index,
                width=source.width,
                height=source.height,
                date_value=date,
                date_precision="" if undated else "year",
            )
        )
    Photo.objects.bulk_create(batch, batch_size=500)
    print(f"Added {count} photos ({Photo.objects.count()} in total).")


def seed_crowd(faces=24):
    """A school performance with `faces` detected faces (faces-cleanup): two named, one
    drawn by hand and waiting for its vote, the rest with no name. Its edit view shows the
    «N caras detectadas · Limpiar caras» chip. Returns the photo."""
    import random

    from catalog.models import Scan
    from scanner.services import images

    if not settings.DEBUG:
        sys.exit("Refusing to seed: set DJANGO_DEBUG=1 and a throw-away DATABASE_URL/DATA_DIR.")
    sha = "c" * 64
    existing = Photo.objects.filter(scan__sha256=sha).first()
    if existing:
        print(f"Crowd photo: /photos/{existing.pk}/?edit=1")
        return existing
    rng = random.Random(683)
    width, height = 1600, 1000
    image = np.full((height, width, 3), (60, 52, 70), np.uint8)
    cv2.rectangle(image, (0, 700), (width, height), (40, 90, 120), -1)  # the stage
    boxes = []
    for index in range(faces):
        row = index // 8
        size = int((90 - row * 22) * rng.uniform(0.8, 1.2))
        x = 60 + (index % 8) * 190 + rng.randint(-20, 20)
        y = 140 + row * 230 + rng.randint(-20, 20)
        cv2.ellipse(
            image,
            (x + size // 2, y + size // 2),
            (size // 2, int(size * 0.6)),
            0,
            0,
            360,
            (150 + rng.randint(0, 60), 170 + rng.randint(0, 40), 205),
            -1,
        )
        boxes.append((x, y, size, int(size * 1.2)))
    scan = Scan.objects.create(reviewed=True, sha256=sha, file_name="demo-crowd.png")
    file_name = f"{sha[:12]}_00.jpg"
    images.save_photo(image, file_name)
    images.make_thumbnails(file_name)
    photo = Photo.objects.create(
        scan=scan,
        file_name=file_name,
        index=0,
        width=width,
        height=height,
        date_value=datetime.date(1994, 6, 18),
        date_precision="exact",
    )
    named = list(Person.objects.filter(is_provisional=False).order_by("pk")[:2])
    for index, (x, y, w, h) in enumerate(boxes):
        Face.objects.create(
            photo=photo,
            x=x,
            y=y,
            w=w,
            h=h,
            score=0.9,
            person=named[index] if index < len(named) else None,
            status=Face.Status.PROPOSED if index == len(named) else Face.Status.ACTIVE,
            source=Face.Source.MANUAL if index == len(named) else Face.Source.AUTO,
        )
    print(f"Crowd photo: /photos/{photo.pk}/?edit=1")
    return photo


def seed_versions():
    """A restored and a colour version (tinted, no engine) on every photo that lacks them:
    the version switch of every screen (docs/spec/display.md, flow `versions`)."""
    from catalog.models import PhotoVariant
    from catalog.services import variant_storage
    from scanner.services import images

    for photo in Photo.objects.prefetch_related("variants"):
        image = cv2.imread(str(images.photo_path(photo.file_name)))
        have = {variant.kind for variant in photo.variants.all()}
        for kind, tint in (("restored", (0, 45, 0)), ("colorized", (0, 0, 70))):
            if image is None or kind in have:
                continue
            tinted = cv2.add(image, np.full_like(image, tint))
            data = cv2.imencode(".jpg", tinted)[1].tobytes()
            key, size = variant_storage.store(data, kind)
            PhotoVariant.objects.create(
                photo=photo, kind=kind, engine="demo", image_key=key, size=size
            )
        display.refresh(photo)
    print("Every photo has a restored and a colour version.")


if __name__ == "__main__":
    if "--usage" in sys.argv:
        seed_usage()
    elif "--many" in sys.argv:
        seed_many(int(sys.argv[sys.argv.index("--many") + 1]))
    elif "--crowd" in sys.argv:
        seed_crowd()
    elif "--versions" in sys.argv:
        seed_versions()
    else:
        main()
        seed_crowd()
        display.refresh_all(Photo.objects.all())  # versions created without the services
