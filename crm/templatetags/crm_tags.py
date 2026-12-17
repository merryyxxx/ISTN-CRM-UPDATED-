from decimal import Decimal

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def can(context, perm):
    request = context.get("request")
    return bool(request and request.user.is_authenticated and request.user.has_crm_perm(perm))


@register.filter
def money(value):
    try:
        d = Decimal(value)
    except Exception:
        return "—"
    return f"Rs. {d:,.2f}"


@register.filter
def phone(value):
    return f"+{value}" if value else ""


@register.filter
def get_item(d, key):
    return d.get(key)


@register.filter
def phone_local(value):
    """Show Nepal mobiles the way staff type them (98XXXXXXXX); other numbers with a +."""
    if not value:
        return ""
    return value[3:] if value.startswith("977") and len(value) == 13 else f"+{value}"


@register.inclusion_tag("crm/_wa_button.html", takes_context=True)
def wa_button(context, kind, pk):
    from crm.models import MessageTemplate
    user = context["request"].user
    perm = {"lead": "leads.edit", "student": "students.view", "enrollment": "reminders"}[kind]
    ok = user.has_crm_perm("messages") and user.has_crm_perm(perm)
    kinds = {"lead": ["FOLLOWUP", "GENERAL"], "student": ["GENERAL", "FOLLOWUP"], "enrollment": ["FEE"]}[kind]
    tpls = list(MessageTemplate.objects.filter(is_active=True, kind__in=kinds)) if ok else []
    from crm import messaging
    senders = messaging.active_senders() if ok else []
    current = messaging.pick_sender(context["request"]) if senders else None
    return {"ok": ok and bool(tpls), "kind": kind, "pk": pk, "templates": tpls, "senders": senders,
            "current": current.pk if current else None}
