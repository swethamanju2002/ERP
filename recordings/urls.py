from django.urls import path

from . import views

app_name = "recordings"
urlpatterns = [
    path("", views.recording_list, name="list"),
    path("upload/", views.recording_upload, name="upload"),
    path("archives/", views.archive_list, name="archives"),
    path("archives/run/", views.archive_run, name="archive_run"),
    path("archives/<int:pk>/download/", views.archive_download, name="archive_download"),
    path("deletions/", views.deletion_log, name="deletions"),
    path("settings/", views.settings_view, name="settings"),
    path("<int:pk>/", views.recording_detail, name="detail"),
    path("<int:pk>/stream/", views.recording_stream, name="stream"),
    path("<int:pk>/download/", views.recording_download, name="download"),
]
