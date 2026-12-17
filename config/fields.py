from django import forms
from django.db import models

from .crypto import decrypt, encrypt


class EncryptedTextField(models.TextField):
    """Transparently encrypts on save and decrypts on load. Not searchable."""

    description = "Text encrypted at rest (Fernet)"

    def from_db_value(self, value, expression, connection):
        return decrypt(value)

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        return encrypt(value)

    def formfield(self, **kwargs):
        kwargs.setdefault("form_class", forms.CharField)
        return super().formfield(**kwargs)


class EncryptedCharField(EncryptedTextField):
    def formfield(self, **kwargs):
        kwargs.setdefault("widget", forms.TextInput)
        return super().formfield(**kwargs)
