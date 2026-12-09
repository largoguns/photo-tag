from django.contrib.auth.decorators import login_not_required
from django.urls import include, path
from django.views.i18n import set_language

from gamification import celebration_views
from notifications import views as notification_views
from scanner import views as scanner_views

from . import pwa, views

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("manifest.webmanifest", pwa.manifest, name="pwa_manifest"),
    path("sw.js", pwa.service_worker, name="pwa_service_worker"),
    path("offline/", pwa.offline, name="pwa_offline"),
    path("whats-new/", views.whats_new, name="whats_new"),
    # Images of push notifications: public, behind a signed token (rich-notifications.md).
    path("n/<str:token>.jpg", notification_views.notify_image, name="notify_image"),
    path("whats-new/seen/", views.whats_new_seen, name="whats_new_seen"),
    path("i18n/setlang/", login_not_required(set_language), name="set_language"),
    path("accounts/", include("accounts.urls")),
    path("admin/archive/", include("exporter.urls")),
    path("notifications/", include("notifications.urls")),
    path("upload/", include("scanner.urls")),
    path("ranking/", include("gamification.urls")),
    # Celebrations of a new level or badge (docs/spec/celebrations.md).
    path("celebrations/next/", celebration_views.celebration_next, name="celebration_next"),
    path(
        "celebrations/<int:pk>/seen/",
        celebration_views.celebration_seen,
        name="celebration_seen",
    ),
    path("videos/", include("videos.urls")),
    path("admin/scan/", scanner_views.scan, name="scan"),
    path("", include("catalog.urls")),
]
