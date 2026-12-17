import io
import time

import pyotp
import qrcode
import qrcode.image.svg
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import PasswordChangeView
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from crm.audit import log_action

from .forms import OTPForm

User = get_user_model()
PENDING_TTL = 300  # seconds allowed between password step and code step
MAX_OTP_TRIES = 5


def _safe_next(request):
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
        return nxt
    return str(settings.LOGIN_REDIRECT_URL)


def login_view(request):
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    form = AuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        if user.otp_enabled:
            request.session["pending_2fa"] = {
                "uid": user.pk, "ts": time.time(), "tries": 0,
                "backend": user.backend, "next": _safe_next(request),
            }
            return redirect("accounts:verify_2fa")
        login(request, user)
        return redirect(_safe_next(request))
    return render(request, "accounts/login.html", {"form": form, "next": request.GET.get("next", "")})


def verify_2fa(request):
    pending = request.session.get("pending_2fa")
    if not pending or time.time() - pending["ts"] > PENDING_TTL:
        request.session.pop("pending_2fa", None)
        messages.error(request, "Your sign-in expired. Please start again.")
        return redirect("accounts:login")
    form = OTPForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = User.objects.filter(pk=pending["uid"], is_active=True).first()
        if user and pyotp.TOTP(user.otp_secret).verify(form.cleaned_data["code"], valid_window=1):
            request.session.pop("pending_2fa", None)
            login(request, user, backend=pending["backend"])
            return redirect(pending["next"])
        pending["tries"] += 1
        request.session["pending_2fa"] = pending
        log_action("LOGIN_FAILED", detail="Wrong 2FA code", request=request, user=user)
        if pending["tries"] >= MAX_OTP_TRIES:
            request.session.pop("pending_2fa", None)
            messages.error(request, "Too many wrong codes. Please sign in again.")
            return redirect("accounts:login")
        form.add_error("code", "That code is not correct. Try the newest code in your authenticator app.")
    return render(request, "accounts/verify_2fa.html", {"form": form})


@login_required
def setup_2fa(request):
    user = request.user
    if user.otp_enabled:
        messages.info(request, "Two-factor authentication is already on for your account.")
        return redirect("crm:dashboard")
    secret = request.session.get("new_otp_secret")
    if not secret:
        secret = pyotp.random_base32()
        request.session["new_otp_secret"] = secret
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.username, issuer_name=settings.TWO_FACTOR_ISSUER)
    form = OTPForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if pyotp.TOTP(secret).verify(form.cleaned_data["code"], valid_window=1):
            user.otp_secret = secret
            user.otp_enabled = True
            user.save(update_fields=["otp_secret", "otp_enabled"])
            request.session.pop("new_otp_secret", None)
            log_action("UPDATE", detail="Enabled two-factor authentication", request=request, user=user)
            messages.success(request, "Two-factor authentication is now on.")
            return redirect("crm:dashboard")
        form.add_error("code", "That code is not correct. Check the time on your phone and try again.")
    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
    buf = io.BytesIO()
    img.save(buf)
    return render(request, "accounts/setup_2fa.html", {
        "form": form, "qr_svg": buf.getvalue().decode(), "secret": secret,
    })


@require_POST
def logout_view(request):
    logout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)


class ChangePasswordView(PasswordChangeView):
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("crm:dashboard")

    def form_valid(self, form):
        messages.success(self.request, "Password changed.")
        return super().form_valid(form)
