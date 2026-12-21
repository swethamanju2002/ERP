from django.urls import path

from . import views

app_name = "finance"
urlpatterns = [
    path("payments/", views.payment_queue, name="payment_queue"),
    path("payments/<int:pk>/decide/", views.payment_decide, name="payment_decide"),
    path("payments/<int:pk>/reverse/", views.payment_reverse, name="payment_reverse"),
    path("payments/report/<int:admission_pk>/", views.payment_report, name="payment_report"),
    path("ledger/", views.ledger, name="ledger"),
    path("ledger/manual/", views.ledger_manual, name="ledger_manual"),
    path("expenses/", views.expense_list, name="expense_list"),
    path("expenses/new/", views.expense_create, name="expense_create"),
    path("expenses/queue/", views.expense_queue, name="expense_queue"),
    path("expenses/categories/", views.category_list, name="category_list"),
    path("expenses/categories/new/", views.category_form, name="category_create"),
    path("expenses/categories/<int:pk>/", views.category_form, name="category_edit"),
    path("expenses/<int:pk>/", views.expense_detail, name="expense_detail"),
    path("expenses/<int:pk>/edit/", views.expense_edit, name="expense_edit"),
    path("expenses/<int:pk>/action/", views.expense_action, name="expense_action"),
    path("refunds/", views.refund_list, name="refund_list"),
    path("refunds/new/<int:admission_pk>/", views.refund_create, name="refund_create"),
    path("refunds/<int:pk>/decide/", views.refund_decide, name="refund_decide"),
]