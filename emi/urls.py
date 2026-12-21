from django.urls import path

from . import views

app_name = "emi"
urlpatterns = [
    path("", views.plan_list, name="plan_list"),
    path("plans/<int:pk>/", views.plan_detail, name="plan_detail"),
    path("plans/<int:pk>/edit/", views.plan_edit, name="plan_edit"),
    path("installments/<int:pk>/", views.installment_detail, name="installment_detail"),
    path("installments/<int:pk>/report/", views.installment_report, name="installment_report"),
    path("upcoming/", views.upcoming, name="upcoming"),
    path("overdue/", views.overdue, name="overdue"),
    path("reminders/", views.reminders, name="reminders"),
]
