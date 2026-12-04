"""Fill a local (throw-away) database with demo data to look at every screen.

Usage (never against the real database):
    export DJANGO_DEBUG=1 DATA_DIR=/tmp/phototag-demo DATABASE_URL=sqlite:////tmp/phototag-demo/db.sqlite3
    python manage.py migrate
    python scripts/agents/seed_demo.py
    python scripts/agents/seed_demo.py --many 3000   # plus N extra photos (gallery at scale)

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
from catalog.models import EventType, Face, Person, Photo, PhotoEvent  # noqa: E402
from catalog.services import voting  # noqa: E402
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
    for center, size in layout:
        angle = float(rng.uniform(-8, 8))
        box = cv2.boxPoints((center, size, angle)).astype(np.int32)
        cv2.fillPoly(page, [box], [int(c) for c in rng.integers(40, 200, 3)])
    return page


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
        scan = Scan.objects.create(sha256=f"{9000 + index:064d}", file_name=f"rosa-{year}.png")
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
    scan = Scan.objects.create(sha256=f"{9100:064d}", file_name="boda-rosa.png")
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
        scan = Scan.objects.create(sha256=f"{9200 + number:064d}", file_name=f"navidad-{year}.png")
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
    seed_players(maria)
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
    print(
        f"Seeded {Photo.objects.count()} photos. Users: demo / maria / pablo / lucia, "
        f"password {PASSWORD}"
    )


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
    """«Copias de seguridad» card (remote-backup.md): a good night, then a failed upload,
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
    sepia = Photo.objects.filter(color_mode=Photo.ColorMode.SEPIA).order_by("pk").first()
    colorize_jobs.enqueue(maria, sepia)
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
    colorize_batches.create(
        demo, Photo.objects.filter(pk__in=[p.pk for p in extra]), "Navidad 1985"
    )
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
    """Three more accepted places, one in the same town as «Casa de los abuelos», for the
    remaining photos: enough for the «¿Dónde es?» quiz (spec 5.14)."""
    from catalog.models import Location
    from catalog.services import catalog_review
    from catalog.services import locations as location_service
    from catalog.services.names import name_key

    points = {
        "Ermita de Gerena": (37.5262, -6.1563, "Gerena"),
        "Puerto de Tarifa": (36.0094, -5.6053, "Tarifa"),
        "Plaza de España": (37.3772, -5.9869, "Sevilla"),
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
    """Four generations with partners, an ex-partner, honorifics, nicknames and friends."""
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
    for index, proposal in enumerate(Proposal.objects.filter(status=Proposal.Status.OPEN)):
        voter = pablo if index % 2 else lucia
        try:
            voting.cast_vote(voter, proposal, 1)
        except Exception:  # closed meanwhile by a previous vote
            continue
    scoring.rebuild()


def seed_many(count):
    """Extra photo rows reusing the demo files, spread over 60 years (gallery at scale)."""
    import random

    from catalog.models import Scan

    sources = list(Photo.objects.order_by("pk")[:16])
    scan = Scan.objects.create(sha256=f"{count:064d}", file_name=f"many-{count}.png")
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


if __name__ == "__main__":
    if "--many" in sys.argv:
        seed_many(int(sys.argv[sys.argv.index("--many") + 1]))
    else:
        main()
