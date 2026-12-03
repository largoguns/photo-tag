from django.urls import path

from . import music_views, views

urlpatterns = [
    path("", views.video_list, name="video_list"),
    path("admin/", views.video_admin, name="video_admin"),
    # Administración → Música (docs/spec/music-tags.md)
    path("admin/music/", music_views.music_admin, name="music_admin"),
    path("admin/music/tags/new/", music_views.music_tag_edit, name="music_tag_new"),
    path("admin/music/tags/<int:pk>/", music_views.music_tag_edit, name="music_tag_edit"),
    path("admin/music/import/", music_views.music_import_start, name="music_import_start"),
    path(
        "admin/music/import/preview/", music_views.music_import_preview, name="music_import_preview"
    ),
    path("admin/music/batches/<int:pk>/", music_views.music_batch, name="music_batch"),
    path(
        "admin/music/batches/<int:pk>/progress/", music_views.music_progress, name="music_progress"
    ),
    path("admin/music/songs/<int:pk>/", music_views.music_song, name="music_song"),
    path("new/person/<int:pk>/", views.new_person_video, name="new_person_video"),
    path("new/person/<int:pk>/preview/", views.person_video_preview, name="person_video_preview"),
    path("new/event/<int:type_pk>/", views.new_event_video, name="new_event_video"),
    path("new/event-type/<int:pk>/", views.new_theme_video, name="new_theme_video"),
    path("music/search/", views.music_search, name="music_search"),
    path("music/choice/", views.music_choice, name="music_choice"),
    path("music/<str:song_id>/preview/", views.music_preview, name="music_preview"),
    path("<int:pk>/", views.video_detail, name="video_detail"),
    path("<int:pk>/status/", views.video_status, name="video_status"),
    path("<int:pk>/cancel/", views.video_cancel, name="video_cancel"),
    path("<int:pk>/regenerate/", views.video_regenerate, name="video_regenerate"),
    path("<int:pk>/delete/", views.video_delete, name="video_delete"),
    path("<int:pk>/file/", views.video_file, name="video_file"),
    path("<int:pk>/download/", views.video_download, name="video_download"),
    path("<int:pk>/thumbnail/", views.video_thumbnail, name="video_thumbnail"),
]
