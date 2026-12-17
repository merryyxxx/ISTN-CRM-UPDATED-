from django.contrib import admin

from .models import (AuditLog, Batch, Course, Enrollment, Expense, Installment, Lead, MessageLog, Payment, Student)


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ("name", "default_fee", "duration", "is_active")
    list_editable = ("default_fee", "is_active")


@admin.register(Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = ("name", "course", "start_date", "instructor", "is_open")
    list_filter = ("course", "is_open")


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "username", "action", "model", "object_repr", "detail", "ip")
    list_filter = ("action", "model")
    search_fields = ("username", "object_repr", "detail")


@admin.register(MessageLog)
class MessageLogAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "student", "to_phone_masked", "template", "status")
    list_filter = ("status",)


# Student/lead/payment records are managed in the CRM screens (so every change is audited
# with the right permissions). Registered read-only here for the owner's convenience.
@admin.register(Student)
class StudentAdmin(ReadOnlyAdmin):
    list_display = ("full_name", "status", "joined_on")
    search_fields = ("full_name",)
    exclude = ("phone", "guardian_phone", "address", "id_number", "notes")


@admin.register(Lead)
class LeadAdmin(ReadOnlyAdmin):
    list_display = ("name", "status", "source", "created_at")
    exclude = ("phone", "notes")


@admin.register(Enrollment)
class EnrollmentAdmin(ReadOnlyAdmin):
    list_display = ("student", "course", "total_fee", "discount", "status")


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdmin):
    list_display = ("receipt_no", "enrollment", "amount", "date", "method", "is_void")


admin.site.register(Expense)
