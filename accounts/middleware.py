from django.conf import settings
from django.shortcuts import redirect

EXEMPT_PREFIXES = ("/accounts/", "/static/", "/webhooks/", "/api/")


class Require2FAMiddleware:
    """If REQUIRE_2FA is on, staff without 2FA must set it up before using the CRM."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            settings.REQUIRE_2FA
            and request.user.is_authenticated
            and not request.user.otp_enabled
            and not request.path.startswith(EXEMPT_PREFIXES)
        ):
            return redirect("accounts:setup_2fa")
        return self.get_response(request)
