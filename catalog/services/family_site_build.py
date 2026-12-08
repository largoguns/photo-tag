"""Generating a website for the family (docs/spec/family-sites.md, «La web generada»).

A folder that works on its own: relative links (it opens from a folder, a ZIP or any
server), no external resource, no internal id (pages and images are named by an HMAC of
the id with the site's own secret), no metadata in the images, `noindex` everywhere. It is
written next to the export for Immich, in /data/export/webs/<slug>/, plus <slug>.zip.

Only what family_sites.select() computes goes in: never notes, nicknames, honorifics,
anecdotes, stories, questions, hints nor descriptions of events.
"""

import hashlib
import hmac
import json
import random
import shutil
from collections import defaultdict
from pathlib import Path

import numpy as np
from django.conf import settings
from django.template.loader import render_to_string
from django.utils import formats, timezone, translation
from django.utils.translation import gettext as _
from PIL import Image

from catalog.models import EventType, Face, PhotoEvent, PhotoVariant
from catalog.services import family_circle, family_sites, life_dates, tree_layout, variant_storage
from scanner.services import images

FULL_SIDE, THUMB_SIDE, AVATAR_SIDE = 2048, 400, 160
FULL_QUALITY, THUMB_QUALITY = 85, 80
MOSAIC = 24
WEBS = "webs"


def webs_dir():
    return Path(settings.EXPORT_DIR) / WEBS


def output_dir(site):
    return webs_dir() / site.slug


def zip_path(site):
    return webs_dir() / f"{site.slug}.zip"


def opaque(site, kind, pk):
    """A short, stable id that tells nothing of the internal one (HMAC with the site's
    secret): the same in every generation, different between sites."""
    digest = hmac.new(site.secret.encode(), f"{kind}:{pk}".encode(), hashlib.sha256)
    return digest.hexdigest()[:12]


# ---------------------------------------------------------------------------
# Images: no metadata, reused while the source and the parameters do not change
# ---------------------------------------------------------------------------


def _clean_jpeg(source, side, quality, box=None):
    """JPEG bytes of `source` at most `side` px, rebuilt from its pixels only (no EXIF,
    XMP, IPTC nor GPS: nothing of the original file but the image)."""
    with Image.open(source) as img:
        img = img.convert("RGB")
        if box is not None:
            img = img.crop(box)
        img.thumbnail((side, side), Image.Resampling.LANCZOS)
        pixels = np.asarray(img)
    clean = Image.fromarray(pixels, "RGB")
    from io import BytesIO

    buffer = BytesIO()
    clean.save(buffer, "JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


class Images:
    """Writes the images of a generation, reusing the previous ones: the cache key is a
    hash of the source's identity (its content hash for versions, file and image version
    for originals) and of the parameters."""

    def __init__(self, site, target):
        self.target = target
        self.cache = webs_dir() / ".cache" / site.slug
        self.cache.mkdir(parents=True, exist_ok=True)
        self.used = set()
        self.reused = 0

    def write(self, relative, source, identity, side, quality, box=None):
        key = hashlib.sha256(f"{identity}|{side}|{quality}|{box}".encode()).hexdigest()
        cached = self.cache / f"{key}.jpg"
        self.used.add(cached.name)
        if cached.exists():
            self.reused += 1
        else:
            data = _clean_jpeg(source, side, quality, box)
            partial = cached.with_suffix(".partial")
            partial.write_bytes(data)
            partial.replace(cached)
        out = self.target / relative
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cached, out)
        return relative

    def prune(self):
        """Cached images no longer used by the site go."""
        for path in self.cache.glob("*.jpg"):
            if path.name not in self.used:
                path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# The content of the site
# ---------------------------------------------------------------------------


def _ai_note(variant):
    """The same discreet note as in the application, for versions made with AI."""
    if variant.engine == "gemini":
        return _("Hecha con IA de Google: puede no ser exacta.")
    if variant.engine == "external":
        from catalog.services import external_versions

        return external_versions.notice(variant)
    if variant.kind == PhotoVariant.Kind.RESTORED and variant.engine == "ai":
        return _("Restaurada con IA: algunos detalles son reconstruidos.")
    if variant.kind == PhotoVariant.Kind.COLORIZED:
        return _("Coloreada automáticamente: los colores son una aproximación.")
    return ""


def _versions(photo_ids):
    """{photo id: {"restored": variant, "color": variant}}: the restored one (any engine)
    and the newest colour one."""
    versions = defaultdict(dict)
    for variant in PhotoVariant.objects.filter(photo_id__in=photo_ids).order_by(
        "photo_id", "-created_at", "-pk"
    ):
        slot = "restored" if variant.kind == PhotoVariant.Kind.RESTORED else "color"
        versions[variant.photo_id].setdefault(slot, variant)
    return versions


def _life_years(person):
    born = life_dates.date_label(person.birth_date, person.birth_precision)
    died = life_dates.date_label(person.death_date, person.death_precision)
    if born and died:
        return f"{born} – {died}"
    if born:
        return born
    if died:
        return f"† {died}"
    return ""


def generate(site, progress=lambda value: None):
    """Write the site and its ZIP; {photo_ids, persons, size}."""
    with translation.override("es"):
        return _generate(site, progress)


def _generate(site, progress):
    selection = family_sites.select(site)
    webs = webs_dir()
    webs.mkdir(parents=True, exist_ok=True)
    target = webs / f".{site.slug}.partial"
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    imgs = Images(site, target)
    circle = selection.circle
    persons = selection.persons
    photos = selection.photos

    def pid(person_id):
        return opaque(site, "person", person_id)

    # Photos: versions, faces with names, date, events (type only) and place.
    versions = _versions(selection.photo_ids)
    faces = defaultdict(list)
    for face in Face.objects.filter(
        photo_id__in=selection.photo_ids, status=Face.Status.ACTIVE, person__isnull=False
    ).order_by("x"):
        faces[face.photo_id].append(face)
    events = defaultdict(list)
    event_groups = defaultdict(list)
    types = {t.pk: t for t in EventType.objects.all()}
    for photo_id, type_id, key in PhotoEvent.objects.filter(
        photo_id__in=selection.photo_ids
    ).values_list("photo_id", "event_type_id", "description_key"):
        group = family_sites.event_key(type_id, key)
        events[photo_id].append((group, types[type_id].name if type_id in types else ""))
        event_groups[group].append(photo_id)
    event_ids = {group: opaque(site, "event", group) for group in event_groups}

    pages = []
    total = max(1, len(photos))
    for index, photo in enumerate(photos):
        key = opaque(site, "photo", photo.pk)
        source = images.photo_path(photo.file_name)
        identity = f"photo:{photo.file_name}:{photo.image_version}"
        rows = [
            {
                "key": "original",
                "label": _("Original"),
                "full": imgs.write(f"img/{key}-o.jpg", source, identity, FULL_SIDE, FULL_QUALITY),
                "thumb": imgs.write(
                    f"img/{key}-o-t.jpg", source, identity, THUMB_SIDE, THUMB_QUALITY
                ),
                "note": "",
            }
        ]
        for slot, label, suffix in (
            ("restored", _("Restaurada"), "r"),
            ("color", _("Color"), "c"),
        ):
            variant = versions[photo.pk].get(slot)
            if variant is None:
                continue
            path = variant_storage.path(variant.image_key)
            if not path.exists():
                continue
            ident = f"variant:{variant.image_key}"
            rows.append(
                {
                    "key": slot,
                    "label": label,
                    "full": imgs.write(
                        f"img/{key}-{suffix}.jpg", path, ident, FULL_SIDE, FULL_QUALITY
                    ),
                    "thumb": imgs.write(
                        f"img/{key}-{suffix}-t.jpg", path, ident, THUMB_SIDE, THUMB_QUALITY
                    ),
                    "note": _ai_note(variant),
                }
            )
        people = []
        for face in faces[photo.pk]:
            person = persons.get(face.person_id)
            if person is None:
                continue
            people.append(
                {
                    "name": family_sites.public_name(person),
                    "id": pid(person.pk) if person.pk in circle else "",
                    "box": {
                        "x": round(100 * face.x / photo.width, 3),
                        "y": round(100 * face.y / photo.height, 3),
                        "w": round(100 * face.w / photo.width, 3),
                        "h": round(100 * face.h / photo.height, 3),
                    },
                }
            )
        pages.append(
            {
                "photo": photo,
                "id": key,
                "versions": rows,
                "thumb": rows[0]["thumb"],
                "people": people,
                "date": photo.date_label(),
                "decade": photo.decade,
                "place": photo.location.name if photo.location_id else "",
                "events": [
                    {"id": event_ids[group], "label": name} for group, name in events[photo.pk]
                ],
                "ratio": f"{photo.width} / {photo.height}",
            }
        )
        progress(70 * (index + 1) / total)
    by_id = {page["photo"].pk: page for page in pages}

    # Persons of the circle: avatar (a face of an included photo), years, kinship.
    graph = selection.graph
    person_photos = defaultdict(list)
    for page in pages:
        for person_id in selection.people[page["photo"].pk]:
            person_photos[person_id].append(page)
    avatars = {}
    for person_id in circle:
        chosen = None
        person = persons.get(person_id)
        for page in person_photos.get(person_id, []):
            for face in faces[page["photo"].pk]:
                if face.person_id == person_id and (
                    chosen is None
                    or face.pk == getattr(person, "avatar_face_id", None)
                    or face.w > chosen[1].w
                ):
                    chosen = (page["photo"], face)
            if chosen and chosen[1].pk == getattr(person, "avatar_face_id", None):
                break
        if chosen is None:
            continue
        photo, face = chosen
        margin = 0.35 * max(face.w, face.h)
        box = (
            int(max(0, face.x - margin)),
            int(max(0, face.y - margin)),
            int(min(photo.width, face.x + face.w + margin)),
            int(min(photo.height, face.y + face.h + margin)),
        )
        avatars[person_id] = imgs.write(
            f"img/p-{pid(person_id)}.jpg",
            images.photo_path(photo.file_name),
            f"avatar:{photo.file_name}:{photo.image_version}",
            AVATAR_SIDE,
            THUMB_QUALITY,
            box,
        )
    progress(80)

    circle_people = []
    for person_id, group in circle.items():
        person = persons.get(person_id)
        if person is None:
            continue
        circle_people.append(
            {
                "person": person,
                "id": pid(person_id),
                "name": family_sites.public_name(person),
                "years": _life_years(person),
                "avatar": avatars.get(person_id, ""),
                "group": group,
                "photos": person_photos.get(person_id, []),
                "kinship": _kinship(graph, person_id, circle, persons, pid),
            }
        )
    circle_people.sort(key=lambda row: row["name"].lower())
    layout = tree_layout.family_tree(
        family_circle.tree_graph(circle, site.include_ex_partners, graph),
        _focus(site, circle),
        up=tree_layout.MAX_GENERATIONS,
        down=tree_layout.MAX_GENERATIONS,
        partners=True,
        in_laws=False,
        direct=True,
    )
    by_person = {row["person"].pk: row for row in circle_people}
    tree_nodes = [
        {"node": node, "row": by_person[node.person_id]}
        for node in layout.nodes
        if node.person_id in by_person
    ]
    generations = defaultdict(list)
    for item in tree_nodes:
        generations[item["node"].level].append(item["row"])

    # Lists: the order of «anterior / siguiente» from each page a photo is opened from.
    lists = {"all": [page["id"] for page in pages]}
    decades = defaultdict(list)
    for page in pages:
        decades[page["decade"] if page["decade"] is not None else "sin-fecha"].append(page)
    for decade, rows in decades.items():
        lists[f"d-{decade}"] = [row["id"] for row in rows]
    event_pages = []
    for group, photo_ids in event_groups.items():
        rows = [by_id[photo_id] for photo_id in photo_ids if photo_id in by_id]
        if not rows:
            continue
        type_id = int(group.split(":")[0])
        years = sorted({row["photo"].date_value.year for row in rows if row["photo"].date_value})
        label = types[type_id].name if type_id in types else ""
        if years:
            label += f" · {years[0]}" + (f"–{years[-1]}" if years[-1] != years[0] else "")
        event_pages.append({"id": event_ids[group], "label": label, "photos": rows})
        lists[f"e-{event_ids[group]}"] = [row["id"] for row in rows]
    event_pages.sort(key=lambda row: row["label"].lower())
    for row in circle_people:
        lists[f"p-{row['id']}"] = [page["id"] for page in row["photos"]]

    shared = {
        "site": site,
        "title": site.name,
        "generated": formats.date_format(timezone.localdate(), "DATE_FORMAT"),
    }

    def page(relative, template, root, **context):
        html = render_to_string(f"family_site/{template}", {**shared, "root": root, **context})
        out = target / relative
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html, encoding="utf-8")

    rng = random.Random(site.secret)  # random but fixed for this site
    mosaic = rng.sample(pages, min(MOSAIC, len(pages)))
    decade_rows = sorted(
        (
            {"key": key, "label": _decade_label(key), "photos": rows}
            for key, rows in decades.items()
        ),
        key=lambda row: (row["key"] == "sin-fecha", str(row["key"])),
    )
    page(
        "index.html",
        "index.html",
        "",
        mosaic=mosaic,
        photos=len(pages),
        people=len(circle_people),
        decades=decade_rows,
        events=event_pages,
    )
    page(
        "personas/index.html",
        "people.html",
        "../",
        generations=[
            {"level": level, "people": sorted(rows, key=lambda r: r["name"].lower())}
            for level, rows in sorted(generations.items())
        ],
        others=[
            row
            for row in circle_people
            if row["person"].pk not in {i["row"]["person"].pk for i in tree_nodes}
        ],
    )
    for row in circle_people:
        page(f"personas/{row['id']}.html", "person.html", "../", row=row, list_key=f"p-{row['id']}")
    for index, item in enumerate(pages):
        previous = pages[index - 1]["id"] if index > 0 else ""
        following = pages[index + 1]["id"] if index + 1 < len(pages) else ""
        page(
            f"fotos/{item['id']}.html",
            "photo.html",
            "../",
            item=item,
            previous=previous,
            following=following,
        )
    page(
        "arbol.html",
        "tree.html",
        "",
        layout=layout,
        nodes=tree_nodes,
        generations=[
            {"level": level, "people": sorted(rows, key=lambda r: r["name"].lower())}
            for level, rows in sorted(generations.items())
        ],
    )
    for row in decade_rows:
        page(
            f"decadas/{row['key']}.html",
            "gallery.html",
            "../",
            heading=row["label"],
            photos=row["photos"],
            list_key=f"d-{row['key']}",
        )
    page("decadas/index.html", "decades.html", "../", decades=decade_rows)
    for row in event_pages:
        page(
            f"eventos/{row['id']}.html",
            "gallery.html",
            "../",
            heading=row["label"],
            photos=row["photos"],
            list_key=f"e-{row['id']}",
        )
    page("eventos/index.html", "events.html", "../", events=event_pages)
    assets = target / "assets"
    assets.mkdir(exist_ok=True)
    for name in ("site.css", "site.js"):
        (assets / name).write_text(render_to_string(f"family_site/assets/{name}"), encoding="utf-8")
    (assets / "lists.js").write_text(
        "window.SITE_LISTS = " + json.dumps(lists, separators=(",", ":")) + ";\n", encoding="utf-8"
    )
    (target / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    progress(90)

    # Swap the folders, then the ZIP (written aside and renamed: never half a file).
    final = output_dir(site)
    old = webs / f".{site.slug}.old"
    shutil.rmtree(old, ignore_errors=True)
    if final.exists():
        final.replace(old)
    target.replace(final)
    shutil.rmtree(old, ignore_errors=True)
    imgs.prune()
    partial = webs / f".{site.slug}.zip.partial"
    archive = shutil.make_archive(str(partial), "zip", root_dir=webs, base_dir=site.slug)
    Path(archive).replace(zip_path(site))
    progress(99)
    return {
        "photo_ids": selection.photo_ids,
        "persons": len(circle_people),
        "size": zip_path(site).stat().st_size,
        "reused": imgs.reused,
    }


def _decade_label(key):
    if key == "sin-fecha":
        return _("Sin fecha")
    return _("Años %(decade)s") % {"decade": key}


def _focus(site, circle):
    for seed in site.seeds.order_by("pk").values_list("pk", flat=True):
        if seed in circle:
            return seed
    return next(iter(circle))


def _kinship(graph, person_id, circle, persons, pid):
    """«Padres», «Hijos», «Pareja», «Hermanos» inside the circle, for the person's page."""
    rows = []
    for label, ids in (
        (_("Padres"), graph.parents[person_id]),
        (_("Pareja"), graph.partners[person_id]),
        (_("Hermanos"), graph.siblings_of(person_id)),
        (_("Hijos"), graph.children[person_id]),
    ):
        members = [
            {"name": family_sites.public_name(persons[other]), "id": pid(other)}
            for other in sorted(ids)
            if other in circle and other in persons
        ]
        if members:
            rows.append({"label": label, "people": members})
    return rows
