"""Main sections keep their <h1> for accessibility but hidden: the navigation already names
them. Detail pages keep a visible title (remove-redundant-page-titles)."""

import re

import pytest
from django.urls import reverse

from catalog.models import Person

H1 = re.compile(r"<h1([^>]*)>")


def _h1_classes(html):
    found = H1.findall(html)
    assert found, "no <h1>"
    return [
        re.search(r'class="([^"]*)"', attrs).group(1) if "class=" in attrs else ""
        for attrs in found
    ]


@pytest.mark.parametrize(
    "url",
    [
        reverse("persons"),
        reverse("persons") + "?filter=birthdays",
        reverse("photo_map"),
        reverse("tree"),
        reverse("gallery"),
        reverse("events"),
    ],
)
def test_main_sections_hide_their_title(client, alice, url):
    client.force_login(alice)
    response = client.get(url)
    assert response.status_code == 200
    assert "visually-hidden" in _h1_classes(response.content.decode())[0]


def test_a_person_page_keeps_its_title_visible(client, alice):
    person = Person.objects.create(display_name="María")
    client.force_login(alice)
    html = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert all("visually-hidden" not in classes for classes in _h1_classes(html))


def test_birthdays_tab_is_short_with_the_full_name_as_label(client, alice):
    client.force_login(alice)
    html = client.get(reverse("persons")).content.decode()
    tabs = html.split('class="segmented audit-tabs persons-tabs', 1)[1].split("</nav>", 1)[0]
    assert 'aria-label="Próximos cumpleaños"' in tabs and 'title="Próximos cumpleaños"' in tabs
    assert "#i-cake" in tabs and "<span>Cumpleaños</span>" in tabs  # an icon, not 🎂


def test_link_segments_fill_the_bar_height():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "static" / "css" / "app.css").read_text()
    link = re.search(r"\.audit-tabs a \{([^}]*)\}", css).group(1)
    span = re.search(r"\.audit-tabs a > span \{([^}]*)\}", css).group(1)
    assert "display: flex" in link
    assert "flex: 1;" in span and "min-height: 40px" in span
    assert ".persons-tabs { flex-wrap: wrap" not in css
    # No other link selector shortens the span again.
    assert not re.search(r"-tabs a > span \{[^}]*[\s;{]height: \d", css)
