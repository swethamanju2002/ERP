from django.contrib import admin

from .models import Expense, ExpenseCategory, LedgerEntry, Payment, Refund


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LedgerEntry)
class LedgerAdmin(ReadOnly):
    list_display = ("txn_id", "txn_date", "entry_type", "direction", "amount")


@admin.register(Payment)
class PaymentAdmin(ReadOnly):
    list_display = ("id", "admission", "amount", "status")


admin.site.register(ExpenseCategory)
admin.site.register(Expense, ReadOnly)
admin.site.register(Refund, ReadOnly)
