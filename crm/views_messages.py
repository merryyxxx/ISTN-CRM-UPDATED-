"""WhatsApp follow-up, bulk compose, queue and message templates."""
from django.contrib import messages
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import messaging, whatsapp
from .forms import SenderForm, TemplateForm
from .models import Course, Enrollment, Lead, LeadSheet, MessageLog, MessageTemplate, SenderNumber, Student
from .views import form_page, perm_required

KIND_PERM = {"lead": "leads.edit", "student": "students.view", "enrollment": "reminders"}


def _back(request, fallback="crm:dashboard"):
    return HttpResponseRedirect(request.META.get("HTTP_REFERER") or reverse(fallback))


def _default_template(kind, user):
    qs = MessageTemplate.objects.filter(is_active=True)
    want = {"lead": "FOLLOWUP", "student": "GENERAL", "enrollment": "FEE"}[kind]
    return qs.filter(kind=want).first() or qs.first()


# --------------------------------------------------- single click-to-chat
@perm_required("messages")
def wa_open(request, kind, pk):
    """Log the follow-up and open the person's WhatsApp chat with the message typed in."""
    if kind not in KIND_PERM or not request.user.has_crm_perm(KIND_PERM[kind]):
        raise Http404
    if kind == "lead":
        obj = get_object_or_404(Lead.objects.select_related("course_interest"), pk=pk)
        rec = messaging._lead_rec(obj, request.user)
    elif kind == "student":
        obj = get_object_or_404(Student, pk=pk)
        rec = messaging._student_rec(obj, request.user)
    else:
        obj = get_object_or_404(Enrollment.objects.select_related("student", "course"), pk=pk)
        rec = messaging._enr_rec(obj, request.user)
    tpl = MessageTemplate.objects.filter(pk=request.GET["t"], is_active=True).first() \
        if request.GET.get("t", "").isdigit() else _default_template(kind, request.user)
    body = tpl.body if tpl else "Namaste {name}, this is {institute}."
    if not rec.ok:
        messages.error(request, f"Cannot open WhatsApp for {rec.name}: {rec.reason.lower()}.")
        return _back(request)
    text = rec.message(body)
    sender = messaging.pick_sender(request, request.GET.get("n"))
    messaging._log(rec, request.user, MessageLog.Status.OPENED, text, template=tpl.name if tpl else "",
                   kind="FOLLOWUP", sender=sender)
    if kind == "lead":
        messaging.touch_lead(obj)
    return redirect(messaging.wa_link(rec.phone, text, sender.link_style if sender else "AUTO"))


# ------------------------------------------------------------------ compose
AUDIENCES = [("leads", "Leads", "leads.edit"), ("students", "Students", "students.view"),
             ("fees", "Students with pending fees", "reminders")]


@perm_required("messages")
def message_compose(request):
    data = request.POST if request.method == "POST" else request.GET
    allowed = [a for a in AUDIENCES if request.user.has_crm_perm(a[2])]
    if not allowed:
        raise Http404
    audience = data.get("audience") or allowed[0][0]
    if audience not in [a[0] for a in allowed]:
        audience = allowed[0][0]
    params = {k: data.get(k, "") for k in ("sheet", "status", "course", "overdue", "ids")}
    recipients = messaging.build_recipients(request.user, audience, params)
    kinds = {"leads": ["FOLLOWUP", "GENERAL"], "students": ["GENERAL", "FOLLOWUP"], "fees": ["FEE"]}[audience]
    templates = list(MessageTemplate.objects.filter(is_active=True, kind__in=kinds))
    templates.sort(key=lambda t: (kinds.index(t.kind), t.name))
    return render(request, "crm/compose.html", {
        "audience": audience, "audiences": allowed, "recipients": recipients, "p": params,
        "ok_count": sum(r.ok for r in recipients), "templates": templates,
        "courses": Course.objects.all(), "sheets": LeadSheet.objects.all(),
        "rv": {r.key: r.vars for r in recipients},
        "statuses": Lead.Status.choices, "student_statuses": Student.Status.choices,
        "api_ready": whatsapp.is_configured(), "max": messaging.MAX_RECIPIENTS,
        "senders": messaging.active_senders(), "current_sender": messaging.pick_sender(request),
        "default_body": (templates[0].body if templates else "Namaste {name}, this is {institute}.")})


@perm_required("messages")
@require_POST
def message_send(request):
    body = request.POST.get("body", "").strip()
    mode = request.POST.get("mode", "queue")
    recipients = [r for r in messaging.resolve_keys(request.user, request.POST.getlist("recipients")) if r.ok]
    if not body:
        messages.error(request, "Write a message first.")
        return redirect("crm:message_compose")
    if not recipients:
        messages.error(request, "Select at least one recipient with a valid phone number.")
        return redirect("crm:message_compose")
    if len(recipients) > messaging.MAX_RECIPIENTS:
        messages.error(request, f"Send to at most {messaging.MAX_RECIPIENTS} people at a time.")
        return redirect("crm:message_compose")
    if mode == "api":
        tpl = MessageTemplate.objects.filter(pk=request.POST.get("api_template"), is_active=True).exclude(api_template="").first()
        if not tpl:
            messages.error(request, "Choose a template that has an approved WhatsApp API template name.")
            return redirect("crm:message_compose")
        cid = messaging.send_via_api(request.user, recipients, tpl, tpl.body)
        messages.success(request, f"{len(recipients)} message(s) processed through the WhatsApp API.")
    else:
        sender = messaging.pick_sender(request, request.POST.get("sender"))
        cid = messaging.create_queue(request.user, recipients, body, label=request.POST.get("label", "")[:80], sender=sender)
        messages.success(request, f"{len(recipients)} message(s) queued. Open them one by one below.")
    return redirect("crm:message_campaign", cid=cid)


@perm_required("messages")
def message_campaign(request, cid):
    logs = list(MessageLog.objects.filter(campaign=cid).select_related("lead", "student", "enrollment__course", "sender").order_by("id"))
    if not logs:
        raise Http404
    counts = {}
    for l in logs:
        counts[l.status] = counts.get(l.status, 0) + 1
    queue = any(l.status in ("QUEUED", "OPENED", "SKIPPED") for l in logs) and all(
        l.status in ("QUEUED", "OPENED", "SKIPPED") for l in logs)
    return render(request, "crm/campaign.html", {
        "logs": logs, "cid": cid, "counts": counts, "queue": queue, "sender": logs[0].sender,
        "done": sum(1 for l in logs if l.status != "QUEUED")})


def _log_for(request, pk):
    log = get_object_or_404(MessageLog.objects.select_related("lead", "student", "enrollment", "sender"), pk=pk)
    if not request.user.has_crm_perm("messages"):
        raise Http404
    return log


@perm_required("messages")
def wa_log_open(request, pk):
    log = _log_for(request, pk)
    phone = messaging.log_phone(log)
    if not messaging.wa_digits(phone) or log.status not in ("QUEUED", "OPENED"):
        messages.error(request, "This message can no longer be opened.")
        return _back(request, "crm:message_list")
    log.status = MessageLog.Status.OPENED
    log.save(update_fields=["status", "updated_at"])
    if log.lead_id:
        messaging.touch_lead(log.lead)
    return redirect(messaging.wa_link(phone, log.body_preview, log.sender.link_style if log.sender else "AUTO"))


@perm_required("messages")
@require_POST
def wa_log_skip(request, pk):
    log = _log_for(request, pk)
    if log.status == "QUEUED":
        log.status = MessageLog.Status.SKIPPED
        log.save(update_fields=["status", "updated_at"])
    return _back(request, "crm:message_list")


# ---------------------------------------------------------- templates admin
@perm_required("templates.edit")
def template_list(request):
    return render(request, "crm/template_list.html", {"items": MessageTemplate.objects.all()})


@perm_required("templates.edit")
def template_new(request):
    form = TemplateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Template saved.")
        return redirect("crm:template_list")
    return form_page(request, form, "New message template", reverse("crm:template_list"),
                     extra={"note": "Placeholders: {name} {full_name} {course} {institute} {amount} {due_date} {balance} {sender}"})


@perm_required("templates.edit")
def template_edit(request, pk):
    t = get_object_or_404(MessageTemplate, pk=pk)
    form = TemplateForm(request.POST or None, instance=t)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Template saved.")
        return redirect("crm:template_list")
    return form_page(request, form, f"Edit template – {t.name}", reverse("crm:template_list"),
                     extra={"note": "Placeholders: {name} {full_name} {course} {institute} {amount} {due_date} {balance} {sender}"})


# ------------------------------------------------------- WhatsApp numbers
@perm_required("senders.edit")
def sender_list(request):
    return render(request, "crm/sender_list.html", {"items": SenderNumber.objects.all()})


@perm_required("senders.edit")
def sender_new(request):
    form = SenderForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "WhatsApp number added.")
        return redirect("crm:sender_list")
    return form_page(request, form, "Add a WhatsApp number", reverse("crm:sender_list"))


@perm_required("senders.edit")
def sender_edit(request, pk):
    obj = get_object_or_404(SenderNumber, pk=pk)
    form = SenderForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Saved.")
        return redirect("crm:sender_list")
    return form_page(request, form, f"Edit {obj.label}", reverse("crm:sender_list"))
