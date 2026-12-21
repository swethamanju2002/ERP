from django.urls import path

from . import views

app_name = "core"
urlpatterns = [
    path("", views.home, name="home"),
    path("business/switch/", views.switch_business, name="switch_business"),
    path("changes/", views.changes, name="changes"),
    path("changes/<int:pk>/decide/", views.change_decide, name="change_decide"),
    path("notifications/", views.notifications, name="notifications"),
    path("sw.js", views.service_worker, name="service_worker"),
    path("push/key/", views.push_key, name="push_key"),
    path("push/subscribe/", views.push_subscribe, name="push_subscribe"),
    path("push/unsubscribe/", views.push_unsubscribe, name="push_unsubscribe"),
    path("notifications/poll/", views.notifications_poll, name="notifications_poll"),
    path("notifications/read-all/", views.notifications_read_all, name="notifications_read_all"),
    path("notifications/<int:pk>/open/", views.notification_open, name="notification_open"),
    path("documents/<int:pk>/", views.document_download, name="document"),
    path("archives/", views.archives, name="archives"),
    path("archives/generate/", views.archive_generate, name="archive_generate"),
    path("archives/<int:pk>/<str:fmt>/", views.archive_download, name="archive_download"),
    path("audit-logs/", views.audit_logs, name="audit_logs"),
    path("email-logs/", views.email_logs, name="email_logs"),
    path("email-logs/<int:pk>/retry/", views.email_retry, name="email_retry"),
    path("email-test/", views.email_test, name="email_test"),
    path("settings/", views.settings_home, name="settings_home"),
    path("settings/<slug:section>/", views.settings_section, name="settings_section"),
]