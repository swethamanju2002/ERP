from django.contrib import admin

from .models import Admission, Course, Student


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "standard_fee", "is_active")


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ("student_id", "full_name", "email", "mobile")
    search_fields = ("student_id", "full_name", "email", "mobile")


@admin.register(Admission)
class AdmissionAdmin(admin.ModelAdmin):
    """Read-mostly: financial/approval state must change only through the audited workflow."""

    list_display = ("student", "course_name", "bde", "status", "payment_status", "final_fee")
    list_filter = ("status", "payment_status")
    readonly_fields = [f.name for f in Admission._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
