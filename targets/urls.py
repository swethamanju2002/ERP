from django.urls import path

from . import views

app_name = "targets"
urlpatterns = [
    path("", views.target_list, name="list"),
    path("new/", views.target_form, name="create"),
    path("<int:pk>/", views.target_form, name="edit"),
    path("<int:pk>/delete/", views.target_delete, name="delete"),
    path("evaluate/", views.evaluate_now, name="evaluate"),
    path("performance/", views.performance, name="performance"),
]
