from django.contrib import admin

from .models import MonthlyArchive


@admin.register(MonthlyArchive)
class MonthlyArchiveAdmin(admin.ModelAdmin):
    list_display = ("year", "month", "version", "generated_at", "emailed_to")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
