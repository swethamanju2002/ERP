from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import Team, User


@admin.register(User)
class E2EUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (("ERP", {"fields": ("role", "phone", "team")}),)
    list_display = ("username", "get_full_name", "role", "team", "is_active")
    list_filter = ("role", "is_active")


admin.site.register(Team)
