"""Progressive Web App endpoints: manifest, service worker and offline page.

All three are public (no session): browsers fetch them without cookies, and they
contain no private data.
"""

import hashlib
import json

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.contrib.staticfiles import finders
from django.http import JsonResponse
from django.shortcuts import render
from django.templatetags.static import static
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET

THEME_COLOR = "#1f5fbf"
BACKGROUND_COLOR = "#f6f5f2"
ICONS = [
    ("img/icons/icon-192.png", "192x192", "any"),
    ("img/icons/icon-512.png", "512x512", "any"),
    ("img/icons/icon-maskable-512.png", "512x512", "maskable"),
]
# Static files every page needs; precached so the app shell loads offline.
SHELL_STATIC = [
    "css/app.css",
    "js/app.js",
    "js/htmx.min.js",
    "img/icons/icon-192.png",
    "img/icons/favicon-32.png",
    "img/icons.svg",
]


def shell_version(urls):
    """Changes whenever a shell file changes: its URL (hashed in production) or its content
    (development serves unhashed names, so the URL alone would never change)."""
    digest = hashlib.sha256("\n".join(urls).encode())
    for path in SHELL_STATIC:
        source = finders.find(path)
        if source:
            with open(source, "rb") as handle:
                digest.update(handle.read())
    return digest.hexdigest()[:12]


@login_not_required
@require_GET
@cache_control(max_age=3600)
def manifest(request):
    data = {
        "id": "/",
        "name": "PhotoTag",
        "short_name": "PhotoTag",
        "description": _("Catalogación colaborativa de las fotos familiares"),
        "lang": get_language(),
        "start_url": "/?source=pwa",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "theme_color": THEME_COLOR,
        "background_color": BACKGROUND_COLOR,
        "icons": [
            {"src": static(path), "sizes": sizes, "type": "image/png", "purpose": purpose}
            for path, sizes, purpose in ICONS
        ],
    }
    return JsonResponse(
        data,
        content_type="application/manifest+json",
        json_dumps_params={"ensure_ascii": False},
    )


# Image views whose versioned URLs the service worker may keep (docs/spec/ui.md, PWA).
IMAGE_ROUTES = [
    ("photo_image", [0, "400"]),
    ("photo_image_kind", [0, "400", "color"]),
    ("face_image", [0]),
    ("scan_preview", [0]),
    ("video_thumbnail", [0]),
]


def image_patterns():
    """Regular expressions (as JS source) of the paths of the image views."""
    import re

    from django.urls import reverse

    patterns = []
    for name, args in IMAGE_ROUTES:
        path = re.escape(reverse(name, args=args))
        path = path.replace("/0/", r"/\d+/").replace(r"/400/", r"/[^/]+/")
        path = path.replace("/color/", "/[^/]+/")
        patterns.append(f"^{path}$")
    return patterns


def visit_pattern():
    """The page of a visit, which the phone keeps (docs/spec/visits.md)."""
    import re

    from django.urls import reverse

    return "^" + re.escape(reverse("visit_detail", args=[0])).replace("/0/", r"/\d+/") + "$"


@login_not_required
@require_GET
@cache_control(no_cache=True)
def service_worker(request):
    from notifications.services import payloads

    shell = [static(path) for path in SHELL_STATIC]
    return render(
        request,
        "pwa/sw.js",
        {
            "shell_urls": shell,
            # The cache name changes whenever a hashed static file changes.
            "cache_version": shell_version(shell),
            "offline_url": "/offline/",
            "static_prefix": settings.STATIC_URL,
            "icon_url": static("img/icons/icon-192.png"),
            "badge_url": static("img/icons/badge-96.png"),
            "image_patterns": image_patterns(),
            "visit_pattern": visit_pattern(),
            # Icon, badge, vibration and «renotify» of each kind (rich-notifications.md).
            # Static URLs, booleans and numbers only: safe as a JS literal.
            "notification_kinds": json.dumps(payloads.service_worker_kinds()),
            "image_cache_entries": settings.SW_IMAGE_CACHE_ENTRIES,
        },
        content_type="application/javascript",
    )


@login_not_required
@require_GET
def offline(request):
    return render(request, "pwa/offline.html")
