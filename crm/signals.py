from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .audit import log_action
from .middleware import audit_is_suppressed
from .models import (Batch, Course, LeadSheet, MessageTemplate, SenderNumber, Enrollment, Expense, Installment, Lead, Payment, Student)

User = get_user_model()
TRACKED = (Lead, LeadSheet, MessageTemplate, SenderNumber, Student, Enrollment, Installment, Payment, Expense, Course, Batch, User)
IGNORED_FIELDS = {"updated_at", "last_login", "phone_idx", "password", "last_contacted"}


@receiver(pre_save)
def _remember_changes(sender, instance, **kwargs):
    if sender not in TRACKED or not instance.pk or audit_is_suppressed():
        return
    old = sender.objects.filter(pk=instance.pk).first()
    if not old:
        return
    changed = []
    for f in sender._meta.concrete_fields:
        if f.name in IGNORED_FIELDS:
            continue
        if getattr(old, f.attname) != getattr(instance, f.attname):
            changed.append(f.name)
    instance._audit_changed = changed


@receiver(post_save)
def _audit_save(sender, instance, created, **kwargs):
    if sender not in TRACKED:
        return
    if created:
        log_action("CREATE", instance)
    else:
        changed = getattr(instance, "_audit_changed", [])
        if changed:
            log_action("UPDATE", instance, detail="Changed: " + ", ".join(changed))


@receiver(post_delete)
def _audit_delete(sender, instance, **kwargs):
    if sender in TRACKED:
        log_action("DELETE", instance)


@receiver(user_logged_in)
def _login(sender, request, user, **kwargs):
    log_action("LOGIN", request=request, user=user, detail="Signed in")


@receiver(user_logged_out)
def _logout(sender, request, user, **kwargs):
    if user:
        log_action("LOGOUT", request=request, user=user)


@receiver(user_login_failed)
def _login_failed(sender, credentials, request=None, **kwargs):
    log_action("LOGIN_FAILED", request=request, detail=f"Failed sign-in for '{credentials.get('username', '')}'"[:500])
