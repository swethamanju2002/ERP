from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("admissions/", include("admissions.urls")),
    path("finance/", include("finance.urls")),
    path("invoices/", include("invoices.urls")),
    path("emi/", include("emi.urls")),
    path("targets/", include("targets.urls")),
    path("reports/", include("reports.urls")),
    path("hr/", include("hr.urls")),
    path("tasks/", include("taskboard.urls")),
    path("learn/", include("learning.urls")),
    path("leads/", include("leads.urls")),
    path("marketing/", include("marketing.urls")),
    path("meetings/", include("meetings.urls")),
    path("recordings/", include("recordings.urls")),
    path("", include("core.urls")),
]
