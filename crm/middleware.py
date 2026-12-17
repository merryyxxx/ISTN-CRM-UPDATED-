import threading

_local = threading.local()


def get_current_request():
    return getattr(_local, "request", None)


class CurrentRequestMiddleware:
    """Makes the current request available to signal handlers (for the audit log)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        _local.request = request
        try:
            return self.get_response(request)
        finally:
            _local.request = None


from contextlib import contextmanager


@contextmanager
def audit_suppressed():
    """Skip per-row audit entries (used for bulk imports; the import itself is audited once)."""
    _local.suppress_audit = True
    try:
        yield
    finally:
        _local.suppress_audit = False


def audit_is_suppressed():
    return getattr(_local, "suppress_audit", False)
