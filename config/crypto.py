"""Field-level encryption helpers.

* Sensitive columns (phone, ID number, address, notes...) are stored encrypted
  with Fernet (AES-128-CBC + HMAC). Keys come from FIELD_ENCRYPTION_KEYS
  (comma separated; the FIRST key encrypts, all keys can decrypt -> key rotation).
* Because encrypted values cannot be searched, phone numbers also get a
  "blind index": an HMAC-SHA256 of the normalised number. It allows exact-match
  lookup (duplicate detection, voice commands) without storing the number in clear.
"""
import hashlib
import hmac
import re

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

PREFIX = "enc1:"
_fernet = None


def _get_fernet():
    global _fernet
    if _fernet is None:
        keys = [k.strip() for k in settings.FIELD_ENCRYPTION_KEYS if k.strip()]
        if not keys:
            raise ImproperlyConfigured("FIELD_ENCRYPTION_KEYS is not set. Run: python manage.py generate_keys")
        _fernet = MultiFernet([Fernet(k.encode()) for k in keys])
    return _fernet


def reset_cache():
    global _fernet
    _fernet = None


def encrypt(value):
    if value is None or value == "":
        return value
    token = _get_fernet().encrypt(str(value).encode("utf-8")).decode("ascii")
    return PREFIX + token


def decrypt(value):
    if value is None or value == "":
        return value
    if not value.startswith(PREFIX):
        return value  # legacy / plain value
    try:
        return _get_fernet().decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise ImproperlyConfigured(
            "Could not decrypt a stored value: FIELD_ENCRYPTION_KEYS does not match the data."
        )


def normalize_phone(raw):
    """Return digits-only international form. Nepal mobiles -> 977XXXXXXXXXX."""
    if not raw:
        return ""
    digits = re.sub(r"\D", "", str(raw))
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("9"):   # Nepal mobile (97/98/96...)
        digits = "977" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        digits = "977" + digits[1:]
    return digits


def phone_index(raw):
    """Blind index (HMAC) for exact-match phone lookup."""
    norm = normalize_phone(raw)
    if not norm:
        return ""
    key = settings.BLIND_INDEX_KEY.encode("utf-8")
    return hmac.new(key, norm.encode("ascii"), hashlib.sha256).hexdigest()


def mask_phone(raw):
    d = normalize_phone(raw)
    if len(d) < 6:
        return "***"
    return f"+{d[:3]}*****{d[-3:]}"
