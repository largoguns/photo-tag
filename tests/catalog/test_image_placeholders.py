"""Images that appear smoothly (docs/spec/ui.md, «Imágenes»): the colour and tiny preview of
every photo, the {% photo_img %} / {% face_img %} tags and the template lint."""

import re
from pathlib import Path

import numpy as np
import pytest
from django.core.management import call_command
from django.template import Context, Template
from django.urls import reverse

from catalog.models import Face, Person, PersonVeto, Photo
from catalog.services import placeholders, vetoes
from scanner.services import images

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"


def _paint(photo, bgr):
    image = np.zeros((600, 800, 3), np.uint8)
    image[:] = bgr
    image[:, :400] = (0, 0, 0)  # half black: the average is darker than the colour
    images.save_photo(image, photo.file_name)
    images.make_thumbnails(photo.file_name)


def test_colour_and_preview_come_from_the_thumbnail(photo):
    _paint(photo, (0, 0, 255))  # red half (BGR)
    assert placeholders.compute(photo)
    photo.refresh_from_db()
    assert re.fullmatch(r"#[0-9a-f]{6}", photo.ph_color)
    r, g, b = (int(photo.ph_color[i : i + 2], 16) for i in (1, 3, 5))
    assert r > g and r > b  # reddish
    assert g > 0  # saturation toned down (× 0.8)
    assert photo.ph_hint.startswith("data:image/webp;base64,")
    assert len(photo.ph_hint) <= placeholders.HINT_MAX_BYTES
    assert photo.ph_version == photo.image_version


def test_noisy_photo_preview_stays_small(photo):
    rng = np.random.default_rng(0)
    images.save_photo(rng.integers(0, 255, (600, 800, 3), dtype=np.uint8), photo.file_name)
    images.make_thumbnails(photo.file_name)
    placeholders.compute(photo)
    photo.refresh_from_db()
    assert len(photo.ph_hint) <= placeholders.HINT_MAX_BYTES


def test_a_new_image_version_is_computed_again(photo):
    placeholders.refresh_stale()
    photo.refresh_from_db()
    grey = photo.ph_color
    assert grey and not placeholders.stale().exists()
    _paint(photo, (255, 0, 0))  # blue half
    Photo.objects.filter(pk=photo.pk).update(image_version=photo.image_version + 1)
    assert list(placeholders.stale()) == [photo]
    placeholders.refresh_stale()
    photo.refresh_from_db()
    assert photo.ph_color != grey
    assert photo.ph_version == photo.image_version


def test_without_thumbnail_nothing_is_read_from_the_original(photo):
    images.thumb_path(photo.file_name, 400).unlink()
    assert not placeholders.compute(photo)
    photo.refresh_from_db()
    assert photo.ph_color == "" and photo.ph_version == photo.image_version
    from catalog.models import MissingThumbnail

    assert MissingThumbnail.objects.filter(photo=photo).exists()


def test_vetoed_faces_leave_only_the_colour(photo, alice):
    person = Person.objects.create(display_name="Tío")
    Face.objects.filter(photo=photo).update(person=person)
    placeholders.compute(photo)
    photo.refresh_from_db()
    assert photo.ph_hint
    vetoes.veto(alice, person)
    photo.refresh_from_db()
    assert photo.ph_hint == ""  # cleared when the veto is added
    placeholders.compute(photo)
    photo.refresh_from_db()
    assert photo.ph_color and photo.ph_hint == ""
    assert PersonVeto.objects.filter(person=person).exists()


def _second_photo(photo, index):
    file_name = f"bbbbbbbbbbbb_{index:02d}.jpg"
    images.save_photo(np.full((300, 400, 3), 90, np.uint8), file_name)
    images.make_thumbnails(file_name)
    return Photo.objects.create(
        scan=photo.scan, file_name=file_name, index=index, width=400, height=300
    )


def test_command_missing_fills_only_the_empty_ones_and_respects_limit(photo):
    Photo.objects.filter(pk=photo.pk).update(ph_color="#123456", ph_hint="")
    others = [_second_photo(photo, i) for i in (1, 2, 3)]
    call_command("photo_placeholders", "--missing", "--limit", "2")
    photo.refresh_from_db()
    assert photo.ph_color == "#123456"  # already had one: untouched
    filled = [p for p in others if Photo.objects.get(pk=p.pk).ph_color]
    assert len(filled) == 2
    call_command("photo_placeholders", "--missing")
    assert not Photo.objects.filter(ph_color="").exists()


def _render(text, **context):
    return Template("{% load catalog_tags %}" + text).render(Context(context))


def test_photo_img_renders_box_size_and_marker(photo):
    photo.ph_color, photo.ph_hint = "#336699", "data:image/webp;base64,AAAA"
    html = _render(
        '{% photo_img photo size=400 sizes="50vw" class="tile" alt="Foto" %}', photo=photo
    )
    assert 'class="ph tile"' in html
    assert "--ph-color:#336699" in html
    assert "aspect-ratio:800 / 600" in html
    assert 'width="800" height="600"' in html
    assert "data-ph" in html and 'loading="lazy"' in html
    assert "--ph-img" not in html  # small images: only the colour
    assert "fetchpriority" not in html
    assert f'src="{reverse("photo_image", args=[photo.pk, 400])}?v=' in html


def test_photo_img_with_hint_and_priority(photo):
    photo.ph_color, photo.ph_hint = "#336699", "data:image/webp;base64,AAAA"
    html = _render("{% photo_img photo size=1600 hint=True priority=True %}", photo=photo)
    assert "ph ph-hint" in html
    assert "--ph-img:url(data:image/webp;base64,AAAA)" in html
    assert 'fetchpriority="high"' in html and 'loading="eager"' in html


def test_photo_img_without_colour_uses_the_neutral_one(photo):
    html = _render("{% photo_img photo %}", photo=photo)
    assert "--ph-color:var(--md-surface-container-high)" in html


def test_face_img_uses_its_photo_colour(photo):
    Photo.objects.filter(pk=photo.pk).update(ph_color="#aa5500")
    face = Face.objects.select_related("photo").filter(photo=photo).first()
    html = _render("{% face_img face size=48 %}", face=face)
    assert "--ph-color:#aa5500" in html and 'width="48" height="48"' in html and "data-ph" in html
    by_id = _render("{% face_img face_id size=48 %}", face_id=face.pk)
    assert "--ph-color:var(--md-surface-container-high)" in by_id


# --- Template lint: no image of a photo, face or cover without its size -------------------

IMG = re.compile(r"<img\b[^>]*>", re.S)
SOURCES = (
    "photo_image",
    "face_url",
    "face_image",
    "person_avatar",
    "scan_preview",
    "video_thumbnail",
)


def _sized(tag):
    return re.search(r"\swidth=", tag) and re.search(r"\sheight=", tag)


def test_template_images_reserve_their_size():
    missing = []
    for path in sorted(TEMPLATES.rglob("*.html")):
        if "family_site" in path.parts:  # the static web for the family: not served here
            continue
        for tag in IMG.findall(path.read_text()):
            if any(source in tag for source in SOURCES) and not _sized(tag):
                missing.append(f"{path.relative_to(TEMPLATES)}: {tag[:90]}")
    assert not missing, "images without width + height:\n" + "\n".join(missing)


@pytest.mark.parametrize("name", ["catalog/_justified_item.html", "catalog/_photo_card.html"])
def test_gallery_tiles_are_placeholder_boxes(name):
    text = (TEMPLATES / name).read_text()
    assert "data-ph-box" in text and "--ph-color" in text and "data-ph" in text
