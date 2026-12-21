from django.urls import path

from . import client_views as cv
from . import views

app_name = "admissions"
urlpatterns = [
    path("", views.admission_list, name="list"),
    path("new/", views.admission_create, name="create"),
    path("manager/", views.manager_queue, name="manager_queue"),
    path("founder/", views.founder_center, name="founder_center"),
    path("courses/", views.course_list, name="course_list"),
    path("courses/new/", views.course_form, name="course_create"),
    path("courses/<int:pk>/", views.course_form, name="course_edit"),
    path("clients/", cv.client_list, name="client_list"),
    path("clients/bills/", cv.client_bills, name="client_bills"),
    path("clients/manager-queue/", cv.client_manager_queue, name="client_manager_queue"),
    path("clients/founder-center/", cv.client_founder_center, name="client_founder_center"),
    path("clients/payments/", cv.client_payment_queue, name="client_payment_queue"),
    path("clients/payments/<int:pk>/decide/", cv.client_payment_decide, name="client_payment_decide"),
    path("clients/payments/<int:pk>/reverse/", cv.client_payment_reverse, name="client_payment_reverse"),
    path("clients/ledger/", cv.client_ledger, name="client_ledger"),
    path("clients/emi/", cv.client_plans, name="client_plans"),
    path("clients/emi/upcoming/", cv.client_upcoming, name="client_upcoming"),
    path("clients/emi/overdue/", cv.client_overdue, name="client_overdue"),
    path("clients/emi/reminders/", cv.client_reminders, name="client_reminders"),
    path("clients/new/", cv.client_create, name="client_create"),
    path("clients/<int:pk>/", cv.client_detail, name="client_detail"),
    path("clients/<int:pk>/edit/", cv.client_edit, name="client_edit"),
    path("clients/<int:pk>/submit/", cv.client_submit, name="client_submit"),
    path("clients/<int:pk>/decide/", cv.client_decide, name="client_decide"),
    path("clients/<int:pk>/cancel/", cv.client_cancel, name="client_cancel"),
    path("clients/<int:pk>/bills/<int:bill_pk>/pdf/", cv.client_bill_pdf, name="client_bill_pdf"),
    path("clients/<int:pk>/pay/", cv.client_payment_report, name="client_payment_report"),
    path("clients/<int:pk>/installments/<int:inst_pk>/pay/", cv.client_payment_report, name="client_instalment_pay"),
    path("clients/<int:pk>/upload/", cv.client_upload, name="client_upload"),
    path("export/<str:fmt>/", views.admission_export, name="export"),
    path("<int:pk>/", views.admission_detail, name="detail"),
    path("<int:pk>/edit/", views.admission_edit, name="edit"),
    path("<int:pk>/decide/", views.admission_decide, name="decide"),
    path("<int:pk>/cancel/", views.admission_cancel, name="cancel"),
]