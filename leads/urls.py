from django.urls import path

from . import views

app_name = "leads"
urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("list/", views.lead_list, name="list"),
    path("assign/", views.lead_assign, name="assign"),
    path("new/<str:line>/", views.lead_new, name="new"),
    path("followups/", views.followups, name="followups"),
    path("import/", views.import_start, name="import"),
    path("import/confirm/", views.import_confirm, name="import_confirm"),
    path("batches/", views.batches, name="batches"),
    path("import/template/<str:line>/", views.template_download, name="template"),
    path("export/", views.export_csv, name="export"),
    path("daily/", views.daily_reports, name="daily_reports"),
    path("daily/new/", views.daily_new, name="daily_new"),
    path("<int:pk>/", views.lead_detail, name="detail"),
    path("<int:pk>/edit/", views.lead_edit, name="edit"),
    path("<int:pk>/log/", views.lead_log, name="log"),
    path("<int:pk>/status/", views.lead_status, name="status"),
]