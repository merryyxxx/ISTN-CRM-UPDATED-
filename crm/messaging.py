"""WhatsApp follow-up and bulk messaging.

Two ways to send, both logged in MessageLog:
  * click-to-chat  (wa.me link): opens the person's chat in WhatsApp / WhatsApp Web with the message
    typed in; a human presses Send. Works with any number, no approval needed, no ban risk.
  * WhatsApp Cloud API: automatic sending, but only with message templates approved by Meta.
"""
import re
import uuid
from urllib.parse import quote

from django.conf import settings
from django.utils import timezone

from config.crypto import mask_phone, normalize_phone

from . import whatsapp
from .models import Enrollment, Lead, MessageLog, SenderNumber, Student
from .services import due_status, pending_enrollments

PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
MAX_RECIPIENTS = 300
SHOW_LIMIT = 500


def render(body, ctx):
    """Replace {name}, {course}... Unknown placeholders are left as typed."""
    return PLACEHOLDER_RE.sub(lambda m: str(ctx.get(m.group(1), m.group(0))), body)


def wa_digits(phone):
    d = normalize_phone(phone)
    return d if 10 <= len(d) <= 15 else ""


def wa_link(phone, text, style="AUTO"):
    """Link that opens the chat with the message typed in. WEB opens WhatsApp Web in this browser."""
    digits, q = wa_digits(phone), quote(text)
    if style == "WEB":
        return f"https://web.whatsapp.com/send?phone={digits}&text={q}"
    return f"https://wa.me/{digits}?text={q}"


def active_senders():
    return list(SenderNumber.objects.filter(is_active=True))


def pick_sender(request, explicit=None):
    """The WhatsApp number to send from: an explicit valid choice (remembered for this session),
    else the one chosen earlier in the session, else the first active number."""
    senders = active_senders()
    if not senders:
        return None
    wanted = explicit or request.session.get("wa_sender")
    chosen = next((x for x in senders if str(x.pk) == str(wanted)), None)
    if chosen and explicit:
        request.session["wa_sender"] = chosen.pk
    return chosen or senders[0]


def _base(user):
    return {"institute": settings.INSTITUTE_NAME, "sender": (user.first_name or user.username) if user else "",
            "amount": "", "due_date": "", "balance": ""}


def _first(name):
    parts = (name or "").split()
    return parts[0] if parts else "there"


def lead_vars(lead, user):
    v = _base(user)
    v.update(name=_first(lead.name), full_name=lead.name,
             course=lead.course_interest.name if lead.course_interest_id else "our courses")
    return v


def student_vars(student, user):
    v = _base(user)
    enr = student.enrollments.filter(status="ACTIVE").select_related("course").first()
    v.update(name=_first(student.full_name), full_name=student.full_name,
             course=enr.course.name if enr else "your course")
    return v


def enrollment_vars(enr, user):
    v = _base(user)
    st = due_status(enr)
    amount = st.due_now if st.due_now > 0 else st.balance
    v.update(name=_first(enr.student.full_name), full_name=enr.student.full_name, course=enr.course.name,
             amount=f"{amount:,.0f}", balance=f"{st.balance:,.0f}",
             due_date=st.due_date.strftime("%d %b %Y") if st.due_date else "")
    return v


class Recipient:
    def __init__(self, kind, obj, name, phone, vars_, opted_out, extra=""):
        self.kind, self.obj, self.name, self.phone, self.vars = kind, obj, name, phone, vars_
        self.key = f"{kind}:{obj.pk}"
        self.extra = extra
        self.reason = ""
        if not wa_digits(phone):
            self.reason = "No valid phone number"
        elif opted_out:
            self.reason = "Opted out of WhatsApp"
        self.ok = not self.reason

    def message(self, body):
        return render(body, self.vars)


def _lead_rec(l, user):
    return Recipient("lead", l, l.name or "(no name)", l.phone, lead_vars(l, user), l.whatsapp_opt_out,
                     extra=l.get_status_display())


def _student_rec(s, user):
    return Recipient("student", s, s.full_name, s.phone, student_vars(s, user), s.whatsapp_opt_out)


def _enr_rec(e, user):
    r = Recipient("enrollment", e, e.student.full_name, e.student.phone, enrollment_vars(e, user),
                  e.student.whatsapp_opt_out, extra=e.course.name)
    return r


def build_recipients(user, audience, p):
    """Audience for the compose page. p = dict of filters from the query string."""
    out = []
    if audience == "leads" and user.has_crm_perm("leads.edit"):
        qs = Lead.objects.select_related("course_interest")
        ids = [int(x) for x in (p.get("ids") or "").split(",") if x.strip().isdigit()]
        if ids:
            qs = qs.filter(pk__in=ids)
        else:
            sheet = p.get("sheet")
            if sheet == "unsorted":
                qs = qs.filter(sheet__isnull=True)
            elif sheet and sheet != "all" and sheet.isdigit():
                qs = qs.filter(sheet_id=int(sheet))
            if p.get("status"):
                qs = qs.filter(status=p["status"])
            else:
                qs = qs.exclude(status__in=["ENROLLED", "LOST"])
        out = [_lead_rec(l, user) for l in qs.order_by("-created_at")[:SHOW_LIMIT]]
    elif audience == "students" and user.has_crm_perm("students.view"):
        qs = Student.objects.filter(status=p.get("status") or "ACTIVE")
        if p.get("course", "").isdigit():
            qs = qs.filter(enrollments__course_id=int(p["course"]), enrollments__status="ACTIVE").distinct()
        out = [_student_rec(s, user) for s in qs.order_by("full_name")[:SHOW_LIMIT]]
    elif audience == "fees" and user.has_crm_perm("reminders"):
        rows = pending_enrollments(only_overdue=p.get("overdue") == "1")
        if p.get("course", "").isdigit():
            rows = [e for e in rows if e.course_id == int(p["course"])]
        out = [_enr_rec(e, user) for e in rows[:SHOW_LIMIT]]
    return out


def resolve_keys(user, keys):
    """Re-load recipients from the database for the chosen keys (never trust phone numbers from the browser)."""
    ids = {"lead": [], "student": [], "enrollment": []}
    for k in keys:
        kind, _, pk = k.partition(":")
        if kind in ids and pk.isdigit():
            ids[kind].append(int(pk))
    out = []
    if user.has_crm_perm("leads.edit") and ids["lead"]:
        out += [_lead_rec(l, user) for l in Lead.objects.select_related("course_interest").filter(pk__in=ids["lead"])]
    if user.has_crm_perm("students.view") and ids["student"]:
        out += [_student_rec(s, user) for s in Student.objects.filter(pk__in=ids["student"])]
    if user.has_crm_perm("reminders") and ids["enrollment"]:
        out += [_enr_rec(e, user) for e in Enrollment.objects.select_related("student", "course").filter(pk__in=ids["enrollment"])]
    return out


def touch_lead(lead):
    lead.last_contacted = timezone.now()
    if lead.status == Lead.Status.NEW:
        lead.status = Lead.Status.CONTACTED
    lead.save()


def _log(r, user, status, body, campaign="", template="", provider_id="", error="", kind="BULK", sender=None):
    return MessageLog.objects.create(
        lead=r.obj if r.kind == "lead" else None,
        student=r.obj if r.kind == "student" else (r.obj.student if r.kind == "enrollment" else None),
        enrollment=r.obj if r.kind == "enrollment" else None,
        to_phone_masked=mask_phone(r.phone), kind=kind, template=template, body_preview=body, status=status,
        provider_id=provider_id, error=error, campaign=campaign, sent_by=user, sender=sender)


def new_campaign():
    return uuid.uuid4().hex[:12]


def create_queue(user, recipients, body, label="", sender=None):
    cid = new_campaign()
    for r in recipients:
        _log(r, user, MessageLog.Status.QUEUED, r.message(body), campaign=cid, template=label, sender=sender)
    return cid


def send_via_api(user, recipients, tpl, body):
    cid = new_campaign()
    keys = [k.strip() for k in tpl.api_params.split(",") if k.strip()]
    for r in recipients:
        text = r.message(body)
        status, pid, err = whatsapp.send_template(
            wa_digits(r.phone), tpl.api_template, settings.WHATSAPP_TEMPLATE_LANG,
            [r.vars.get(k, "") for k in keys])
        _log(r, user, status, text, campaign=cid, template=tpl.api_template, provider_id=pid, error=err)
        if status in (MessageLog.Status.SENT, MessageLog.Status.SIMULATED) and r.kind == "lead":
            touch_lead(r.obj)
    return cid


def log_phone(log):
    """Phone number behind a queued log entry, read fresh from the (encrypted) record."""
    if log.lead_id:
        return log.lead.phone
    if log.student_id:
        return log.student.phone
    return ""
