from django.urls import path

from gamification import views

urlpatterns = [
    path("", views.ranking, name="ranking"),
    path("quiz/", views.quiz_home, name="quiz_home"),
    path("quiz/start/", views.quiz_start, name="quiz_start"),
    path("quiz/<int:pk>/", views.quiz_play, name="quiz_play"),
    path("quiz/<int:pk>/answer/", views.quiz_answer, name="quiz_answer"),
    path("quiz/<int:pk>/image/<int:index>/<int:level>/", views.quiz_image, name="quiz_image"),
    path(
        "quiz/<int:pk>/<int:index>/eyes/<int:number>.jpg",
        views.quiz_eye_strip,
        name="quiz_eye_strip",
    ),
    path("quiz/<int:pk>/<int:index>/photo.jpg", views.quiz_eye_photo, name="quiz_eye_photo"),
]
