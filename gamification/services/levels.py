"""Levels: family-themed names reached by points (docs/spec/gamification.md).

21 levels: three full rounds of belts, from white to black, then again with a star (★) and
with two (★★). The level always follows the total points, so new levels need no rebuild:
whoever already had the points is at the level that matches them.
"""

from dataclasses import dataclass

from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

LEVELS = [
    (0, _("Curioso")),
    (50, _("Aprendiz de archivero")),
    (150, _("Archivero")),
    (400, _("Detective de familia")),
    (900, _("Cronista")),
    (1800, _("Memoria de la familia")),
    (3500, _("Guardián del álbum")),
    (5000, _("Rastreador de raíces")),
    (6500, _("Restaurador de recuerdos")),
    (8000, _("Historiador de la familia")),
    (10000, _("Custodio de generaciones")),
    (12000, _("Narrador del linaje")),
    (14500, _("Maestro archivero")),
    (17000, _("Gran cronista")),
    (20000, _("Sabio de la familia")),
    (23500, _("Guardián del legado")),
    (27000, _("Memoria viva")),
    (31000, _("Alma del álbum")),
    (35500, _("Leyenda de la familia")),
    (40000, _("Raíz de la familia")),
    (45000, _("Corazón del álbum")),
]
MAX_LEVEL = len(LEVELS)

# The belts, in order; level n has belt ((n − 1) mod 7) + 1 and (n − 1) div 7 stars.
BELTS = [
    _("blanco"),
    _("amarillo"),
    _("naranja"),
    _("verde"),
    _("azul"),
    _("marrón"),
    _("negro"),
]


def belt_of(number):
    """(belt 1–7, stars 0–2) of a level."""
    return (number - 1) % len(BELTS) + 1, (number - 1) // len(BELTS)


def stars_text(stars):
    return "★" * stars


def belt_label(number):
    """«Cinturón amarillo ★»."""
    belt, stars = belt_of(number)
    label = capfirst(_("Cinturón %(colour)s") % {"colour": BELTS[belt - 1]})
    return f"{label} {stars_text(stars)}".strip()


def belt_description(number):
    """For the ring's title: «cinturón amarillo con una estrella»."""
    belt, stars = belt_of(number)
    colour = BELTS[belt - 1]
    if not stars:
        return _("cinturón %(colour)s") % {"colour": colour}
    return ngettext(
        "cinturón %(colour)s con una estrella",
        "cinturón %(colour)s con %(stars)s estrellas",
        stars,
    ) % {"colour": colour, "stars": stars}


@dataclass
class Level:
    number: int  # 1-based
    name: str
    points: int
    next_name: str | None
    next_at: int | None

    @property
    def missing(self):
        return max(0, self.next_at - self.points) if self.next_at is not None else 0

    @property
    def percent(self):
        if self.next_at is None:
            return 100
        start = LEVELS[self.number - 1][0]
        return round(100 * (self.points - start) / (self.next_at - start))

    @property
    def is_max(self):
        return self.number == MAX_LEVEL

    @property
    def belt(self):
        return belt_of(self.number)[0]

    @property
    def stars(self):
        return belt_of(self.number)[1]

    @property
    def belt_label(self):
        return belt_label(self.number)


def level_for(points):
    index = max(i for i, (threshold, _name) in enumerate(LEVELS) if points >= threshold)
    following = LEVELS[index + 1] if index + 1 < len(LEVELS) else (None, None)
    return Level(
        number=index + 1,
        name=LEVELS[index][1],
        points=points,
        next_name=following[1],
        next_at=following[0],
    )
