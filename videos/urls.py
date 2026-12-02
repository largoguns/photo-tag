from django.urls import path

from . import views

urlpatterns = [
    path("", views.video_list, name="video_list"),
    path("admin/", views.video_admin, name="video_admin"),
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
