from django.contrib import admin

from .models import Invoice


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    """Read-only: documents change only through the audited invoice workflow."""

    list_display = ("number", "doc_type", "status", "total", "issue_date")
    list_filter = ("doc_type", "status")
    search_fields = ("number", "bill_to_name")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
