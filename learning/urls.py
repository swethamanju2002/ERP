from django.urls import path

from . import views, views_r5 as r5

app_name = "learning"
urlpatterns = [
    path("trainer/", views.trainer_hub, name="trainer_hub"),
    path("batches/", views.batch_list, name="batch_list"),
    path("batches/<int:pk>/classlog/", views.batch_classlog, name="batch_classlog"),
    path("batches/new/", views.batch_form, name="batch_create"),
    path("batches/<int:pk>/", views.batch_detail, name="batch_detail"),
    path("batches/<int:pk>/edit/", views.batch_form, name="batch_edit"),
    path("batches/<int:pk>/add-student/", views.batch_add_student, name="batch_add_student"),
    path("batches/<int:pk>/remove-student/<int:student_pk>/", views.batch_remove_student, name="batch_remove_student"),
    path("batches/<int:pk>/topics/<int:topic_pk>/", views.topic_progress, name="topic_progress"),
    path("batches/<int:pk>/attendance/", views.batch_attendance, name="batch_attendance"),
    path("syllabus/", views.syllabus_courses, name="syllabus_courses"),
    path("syllabus/<int:pk>/", views.syllabus_course, name="syllabus_course"),
    path("syllabus/<int:pk>/topics/<int:topic_pk>/delete/", views.syllabus_topic_delete, name="syllabus_topic_delete"),
    path("attendance/", views.my_attendance, name="my_attendance"),
    path("syllabus-progress/", views.my_syllabus, name="my_syllabus"),
    # Round 5
    path("tests/", r5.test_list, name="test_list"),
    path("tests/new/", r5.test_new, name="test_new"),
    path("tests/<int:pk>/", r5.test_detail, name="test_detail"),
    path("tests/<int:pk>/marks/", r5.test_save_marks, name="test_save_marks"),
    path("tests/<int:pk>/publish/", r5.test_publish, name="test_publish"),
    path("validations/", r5.my_validations, name="my_validations"),
    path("projects/", r5.project_list, name="project_list"),
    path("projects/new/", r5.project_new, name="project_new"),
    path("projects/<int:pk>/", r5.project_detail, name="project_detail"),
    path("projects/<int:pk>/review/", r5.project_review, name="project_review"),
    path("projects/<int:pk>/resubmit/", r5.project_resubmit, name="project_resubmit"),
    path("projects/<int:pk>/file/<int:version>/", r5.project_file, name="project_file"),
    path("leave/", r5.leave_list, name="leave_list"),
    path("leave/new/", r5.leave_new, name="leave_new"),
    path("leave/<int:pk>/", r5.leave_detail, name="leave_detail"),
    path("leave/<int:pk>/decide/", r5.leave_decide, name="leave_decide"),
    path("leave/<int:pk>/cancel/", r5.leave_cancel, name="leave_cancel"),
    path("leave/<int:pk>/file/", r5.leave_file, name="leave_file"),
]
