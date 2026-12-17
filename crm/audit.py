from .middleware import audit_is_suppressed, get_current_request


def _client_ip(request):
    if request is None:
        return None
    from django.conf import settings
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff and getattr(settings, "AXES_IPWARE_PROXY_COUNT", 0):
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            return parts[-settings.AXES_IPWARE_PROXY_COUNT] if len(parts) >= settings.AXES_IPWARE_PROXY_COUNT else parts[0]
    return request.META.get("REMOTE_ADDR") or None


def log_action(action, instance=None, detail="", request=None, user=None, model="", object_id="", object_repr=""):
    """Write an audit entry. Never stores field VALUES (only field names) so
    the log itself cannot leak sensitive data."""
    from .models import AuditLog

    if audit_is_suppressed():
        return
    request = request or get_current_request()
    if user is None and request is not None and getattr(request, "user", None) is not None \
            and request.user.is_authenticated:
        user = request.user
    if instance is not None:
        model = model or instance.__class__.__name__
        object_id = object_id or str(instance.pk or "")
        object_repr = object_repr or str(instance)[:200]
    try:
        ip = _client_ip(request)
        AuditLog.objects.create(
            user=user if (user is not None and getattr(user, "pk", None)) else None,
            username=(getattr(user, "username", "") or "")[:150],
            action=action, model=model, object_id=object_id[:40], object_repr=object_repr[:200],
            detail=detail[:500], ip=ip,
        )
    except Exception:  # auditing must never break the app
        import logging
        logging.getLogger(__name__).exception("Audit log write failed")
