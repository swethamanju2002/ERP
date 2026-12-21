from django.urls import path

from . import views

app_name = "reports"
urlpatterns = [
    path("", views.index, name="index"),
    path("monthly/", views.monthly_financial, name="monthly"),
    path("yearly/", views.yearly_financial, name="yearly"),
    path("<slug:slug>/", views.report_view, name="report"),
]
