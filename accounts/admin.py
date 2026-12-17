from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.action(description="Reset two-factor authentication (user must set it up again)")
def reset_2fa(modeladmin, request, queryset):
    queryset.update(otp_enabled=False, otp_secret="")


@admin.register(User)
class CRMUserAdmin(UserAdmin):
    list_display = ("username", "first_name", "last_name", "role", "otp_enabled", "is_active", "last_login")
    list_filter = ("role", "is_active", "otp_enabled")
    actions = [reset_2fa]
    fieldsets = UserAdmin.fieldsets + (("CRM", {"fields": ("role", "otp_enabled")}),)
    add_fieldsets = UserAdmin.add_fieldsets + (("CRM", {"fields": ("role", "first_name", "last_name", "email")}),)
    readonly_fields = ("otp_enabled",)
