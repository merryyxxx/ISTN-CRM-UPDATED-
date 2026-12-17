from django.contrib import admin
from django.shortcuts import redirect
from django.urls import include, path
from django.conf import settings


def _admin_login_redirect(request, extra_context=None):
    """Force the Django admin through our own login (password + 2FA)."""
    from django.utils.http import urlencode
    return redirect(f"/accounts/login/?{urlencode({'next': request.get_full_path()})}")


admin.site.login = _admin_login_redirect
admin.site.site_header = "ISTN CRM administration"
admin.site.site_title = "ISTN CRM admin"

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("", include("crm.urls")),
]
