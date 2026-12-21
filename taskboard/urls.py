from django.urls import path

from . import views

app_name = "taskboard"
urlpatterns = [
    path("", views.my_tasks, name="mine"),
    path("team/", views.team_tasks, name="team"),
    path("team/all/", views.team_tasks_all, name="team_all"),
    path("team/<int:pk>/", views.team_person, name="team_person"),
    path("new/", views.task_new, name="new"),
    path("<int:pk>/", views.task_detail, name="detail"),
    path("<int:pk>/edit/", views.task_edit, name="edit"),
    path("<int:pk>/progress/", views.task_progress, name="progress"),
    path("<int:pk>/review/", views.task_review, name="review"),
    path("<int:pk>/attach/", views.task_attach, name="attach"),
    path("<int:pk>/extend/", views.task_extend, name="extend"),
    path("files/<int:pk>/", views.attachment, name="file"),
    path("files/<int:pk>/delete/", views.attachment_delete, name="file_delete"),
]