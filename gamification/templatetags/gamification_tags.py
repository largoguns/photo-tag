from django import template
from django.utils.html import format_html
from django.utils.translation import gettext as _

from gamification.services.levels import MAX_LEVEL, belt_description, belt_of, stars_text

register = template.Library()


@register.simple_tag
def level_ring(level):
    """Attributes of the belt ring: the colour of the level's belt, filling with the next
    level's, and its stars (belt-1…7, stars-1/2). At the last level the ring is full."""
    number = level.number
    belt, stars = belt_of(number)
    following = belt_of(min(number + 1, MAX_LEVEL))[0]
    percent = 100 if level.is_max else level.percent
    title = _("Nivel %(number)s · %(name)s · %(belt)s · %(percent)s %%") % {
        "number": number,
        "name": level.name,
        "belt": belt_description(number),
        "percent": level.percent,
    }
    stars_class = f" stars-{stars}" if stars else ""
    return format_html(
        'class="level-ring belt-{}{}" style="--p: {}; --current: var(--belt-{}); '
        '--next: var(--belt-{})" title="{}" data-stars="{}"',
        belt,
        stars_class,
        percent,
        belt,
        following,
        title,
        stars_text(stars),
    )
