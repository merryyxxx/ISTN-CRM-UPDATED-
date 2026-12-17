from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models

from config.fields import EncryptedCharField


class CRMUserManager(UserManager):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", "OWNER")
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    class Role(models.TextChoices):
        OWNER = "OWNER", "Owner (full access)"
        COUNSELLOR = "COUNSELLOR", "Counsellor (leads & students)"
        ACCOUNTANT = "ACCOUNTANT", "Accountant (fees & finance)"

    role = models.CharField(max_length=20, choices=Role.choices, default=Role.COUNSELLOR)
    otp_secret = EncryptedCharField(blank=True, default="")
    otp_enabled = models.BooleanField(default=False)

    objects = CRMUserManager()

    def has_crm_perm(self, perm):
        from .permissions import has_perm
        return has_perm(self, perm)

    def __str__(self):
        return self.get_full_name() or self.username
