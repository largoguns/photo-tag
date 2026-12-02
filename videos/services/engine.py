"""The three interchangeable stages of the video engine (docs/spec/videos.md, section 2).

1. Selection: a Source turns a collection (person, event, theme...) into a Selection,
   an ordered list of Items (faces or photos), optionally grouped in chapters.
2. Style: a Style turns a Selection into timeline clips (years, morph, Ken Burns).
3. Montage (montage.py): cover, captions, credits, music and encoding, common to all.

Sources and styles register themselves in SOURCES and STYLES by key, so adding one
does not change the other stages.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Protocol

import cv2
import numpy as np

from videos.services import canvas as canvases

FACE = "face"
PHOTO = "photo"


@dataclass(frozen=True)
class Item:
    """One element of a video: a face (person styles) or a photo (photo styles)."""

    kind: str
    pk: int
    year: int | None = None
    label: str = ""  # fixed caption for the item, if any
    chapter: str = ""  # title of the chapter the item belongs to, if any
    decade: int | None = None  # dated only by decade (1980): captioned «años 80» when rendered
    focus: int | None = None  # face the movement ends on (Ken Burns), instead of all faces

    def to_json(self):
        return {key: value for key, value in asdict(self).items() if value not in (None, "")}

    @classmethod
    def from_json(cls, data):
        return cls(
            kind=data["kind"],
            pk=int(data["pk"]),
            year=data.get("year"),
            label=data.get("label", ""),
            chapter=data.get("chapter", ""),
            decade=data.get("decade"),
            focus=data.get("focus"),
        )


@dataclass
class Selection:
    title: str
    items: list[Item]
    year_from: int | None = None
    year_to: int | None = None

    @property
    def years_label(self):
        if self.year_from and self.year_to and self.year_from != self.year_to:
            return f"{self.year_from}–{self.year_to}"
        return str(self.year_from or self.year_to or "")

    def chapters(self):
        """[(title, [items])] grouping consecutive items with the same chapter title."""
        groups = []
        for item in self.items:
            if groups and groups[-1][0] == item.chapter:
                groups[-1][1].append(item)
            else:
                groups.append((item.chapter, [item]))
        return groups

    @classmethod
    def from_job(cls, job):
        return cls(
            title=job.title,
            items=[Item.from_json(data) for data in job.items or []],
            year_from=job.year_from,
            year_to=job.year_to,
        )


def items_to_json(items):
    return [item.to_json() for item in items]


def fingerprint(items):
    """Hash of the elements of a collection, to know when its video is outdated."""
    canonical = json.dumps(
        [item.to_json() if isinstance(item, Item) else item for item in items],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def load_item_image(item):
    """BGR image of the photo an item comes from (a face item loads its whole photo)."""
    from catalog.models import Face, Photo
    from scanner.services.images import photo_path

    if item.kind == FACE:
        photo = Face.objects.select_related("photo").get(pk=item.pk).photo
    else:
        photo = Photo.objects.get(pk=item.pk)
    image = cv2.imread(str(photo_path(photo.file_name)), cv2.IMREAD_COLOR)
    if image is None:
        raise FileNotFoundError(photo.file_name)
    return image


@dataclass
class RenderContext:
    canvas: canvases.Canvas
    options: dict = field(default_factory=dict)
    load_image: Callable[[Item], np.ndarray] | None = None

    def __post_init__(self):
        if self.load_image is None:
            self.load_image = lambda item: load_item_image(item)

    def option(self, name, default=None):
        return self.options.get(name, default)


class Source(Protocol):
    def select(self, **kwargs) -> Selection: ...


class Style(Protocol):
    def clips(self, selection: Selection, ctx: RenderContext) -> list: ...


SOURCES: dict[str, Source] = {}
STYLES: dict[str, Style] = {}


def register_source(key, source):
    SOURCES[key] = source
    return source


def register_style(key, style):
    STYLES[key] = style
    return style
