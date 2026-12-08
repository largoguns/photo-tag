from django.urls import path

from scanner import views

urlpatterns = [
    path("", views.upload, name="upload"),
    path("mobile/", views.mobile, name="upload_mobile"),
]
