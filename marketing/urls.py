from django.urls import path

from leads import views as lead_views
from . import views, views_more as more

app_name = "marketing"
urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    # content
    path("content/", views.content_list, name="content_list"),
    path("content/new/", views.content_new, name="content_new"),
    path("content/<int:pk>/", views.content_detail, name="content_detail"),
    path("content/<int:pk>/edit/", views.content_edit, name="content_edit"),
    path("content/<int:pk>/submit/", views.content_submit, name="content_submit"),
    path("content/<int:pk>/decide/<int:step_pk>/", views.content_decide, name="content_decide"),
    path("content/<int:pk>/files/", views.content_files, name="content_files"),
    path("content/<int:pk>/files/<int:file_pk>/remove/", views.file_remove, name="file_remove"),
    path("content/<int:pk>/delete/", views.content_delete, name="content_delete"),
    path("content/<int:pk>/schedule/", views.publish_schedule, name="publish_schedule"),
    path("files/<int:pk>/", views.file_view, name="file"),
    # approvals + publishing
    path("approvals/", views.approvals, name="approvals"),
    path("calendar/", views.calendar_view, name="calendar"),
    path("publishing/", views.publishing_page, name="publishing"),
    path("publishing/<int:rec_pk>/reschedule/", views.publish_reschedule, name="publish_reschedule"),
    path("publishing/<int:rec_pk>/published/", views.publish_done, name="publish_done"),
    path("publishing/<int:rec_pk>/failed/", views.publish_failed, name="publish_failed"),
    path("publishing/<int:rec_pk>/cancel/", views.publish_cancel, name="publish_cancel"),
    # campaigns
    path("campaigns/", more.campaign_list, name="campaign_list"),
    path("campaigns/new/", more.campaign_new, name="campaign_new"),
    path("campaigns/<int:pk>/", more.campaign_detail, name="campaign_detail"),
    path("campaigns/<int:pk>/edit/", more.campaign_edit, name="campaign_edit"),
    path("campaigns/<int:pk>/submit/", more.campaign_submit, name="campaign_submit"),
    path("campaigns/<int:pk>/decide/<int:step_pk>/", more.campaign_decide, name="campaign_decide"),
    path("campaigns/<int:pk>/results/", more.campaign_results, name="campaign_results"),
    path("campaigns/<int:pk>/status/", more.campaign_status, name="campaign_status"),
    # tasks, leads, reports
    path("tasks/", more.tasks_list, name="tasks"),
    path("tasks/new/", more.task_new, name="task_new"),
    path("leads/", more.leads_tracking, name="leads"),
    path("leads/import/", lead_views.import_start, {"mk": True}, name="leads_import"),
    path("leads/import/confirm/", lead_views.import_confirm, {"mk": True}, name="leads_import_confirm"),
    path("reports/", more.reports, name="reports"),
    path("analytics/", more.analytics_list, name="analytics"),
    path("analytics/new/", more.analytics_new, name="analytics_new"),
    path("daily/", more.daily_reports, name="daily_reports"),
    path("daily/new/", more.daily_new, name="daily_new"),
    path("interns/", more.interns, name="interns"),
    path("interns/<int:pk>/", more.intern_detail, name="intern_detail"),
    path("library/", more.library, name="library"),
    path("library/upload/", more.library_upload, name="library_upload"),
    path("library/<int:pk>/delete/", more.library_delete, name="library_delete"),
    path("settings/", more.settings_page, name="settings"),
]