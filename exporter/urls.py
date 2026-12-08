from django.urls import path

from exporter import views

urlpatterns = [
    path("", views.export_home, name="export_home"),
    path("start/", views.export_start, name="export_start"),
    path("backups/card/", views.backup_card, name="backup_card"),
    path("backups/now/", views.backup_now, name="backup_now"),
    path("backups/check/", views.backup_check, name="backup_check"),
    path("backups/local-copy/", views.backup_local_copy, name="backup_local_copy"),
    path("backups/restore-test/", views.backup_restore_test, name="backup_restore_test"),
]
