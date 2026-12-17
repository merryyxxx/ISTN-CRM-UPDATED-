"""WhatsApp Business Cloud API integration (official Meta API).

Business-initiated messages MUST use a template pre-approved in Meta Business Manager.
If WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID are missing, messages are SIMULATED
(logged, not sent) so you can test the whole flow safely.
"""
import json
import logging
from datetime import date, timedelta

import requests
from django.conf import settings
from django.utils import timezone

from config.crypto import mask_phone, normalize_phone, phone_index

from .audit import log_action
from .models import Enrollment, Lead, MessageLog, Student
from .services import ZERO, due_status

log = logging.getLogger(__name__)

BODY_UPCOMING = ("Namaste {name}, a friendly reminder from " + "{inst}" +
                 ": your fee of Rs. {amount} for {course} is due on {date}. "
                 "Please clear it at your earliest convenience. Thank you.")
BODY_OVERDUE = ("Namaste {name}, a reminder from {inst}: your fee of Rs. {amount} for {course} "
                "was due on {date}. Please clear it at your earliest convenience. Thank you.")


def is_configured():
    return bool(settings.WHATSAPP_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID)


def _money(x):
    return f"{x:,.0f}" if x == x.to_integral() else f"{x:,.2f}"


def send_template(to_digits, template, lang, params):
    """Returns (status, provider_message_id, error)."""
    if not (10 <= len(to_digits) <= 15):
        return MessageLog.Status.FAILED, "", "Invalid phone number"
    if not is_configured():
        return MessageLog.Status.SIMULATED, "", ""
    url = f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
    payload = {
        "messaging_product": "whatsapp", "to": to_digits, "type": "template",
        "template": {"name": template, "language": {"code": lang},
                     "components": [{"type": "body",
                                     "parameters": [{"type": "text", "text": str(p)} for p in params]}]},
    }
    try:
        r = requests.post(url, json=payload, timeout=15,
                          headers={"Authorization": f"Bearer {settings.WHATSAPP_TOKEN}"})
        data = r.json() if r.content else {}
        if r.ok and data.get("messages"):
            return MessageLog.Status.SENT, data["messages"][0].get("id", ""), ""
        err = (data.get("error") or {}).get("message") or f"HTTP {r.status_code}"
        return MessageLog.Status.FAILED, "", err[:500]
    except (requests.RequestException, ValueError) as exc:
        log.warning("WhatsApp send failed: %s", exc.__class__.__name__)
        return MessageLog.Status.FAILED, "", f"Network error: {exc.__class__.__name__}"


def send_fee_reminder(enrollment, user=None, dedupe_key="", amount=None, due_date=None):
    """Send (or simulate) a fee reminder for one enrolment. Always writes a MessageLog."""
    student = enrollment.student
    st = due_status(enrollment)
    masked = mask_phone(student.phone)

    def _log(status, error="", body="", template="", provider_id=""):
        entry = MessageLog.objects.create(
            student=student, enrollment=enrollment, to_phone_masked=masked, kind="FEE_REMINDER",
            template=template, body_preview=body, status=status, provider_id=provider_id,
            error=error, dedupe_key=dedupe_key, sent_by=user)
        log_action("REMINDER", enrollment, detail=f"WhatsApp reminder {status}")
        return entry

    if student.whatsapp_opt_out:
        return _log(MessageLog.Status.SKIPPED, "Student opted out of WhatsApp messages")
    if st.balance <= 0:
        return _log(MessageLog.Status.SKIPPED, "No pending balance")

    amount = amount if amount is not None else (st.due_now if st.due_now > 0 else st.balance)
    due = due_date or st.due_date or date.today()
    overdue = due < date.today()
    template = settings.WHATSAPP_OVERDUE_TEMPLATE if overdue else settings.WHATSAPP_FEE_TEMPLATE
    fields = dict(name=student.first_name or student.full_name, inst=settings.INSTITUTE_NAME,
                  amount=_money(amount), course=enrollment.course.name, date=due.strftime("%d %b %Y"))
    body = (BODY_OVERDUE if overdue else BODY_UPCOMING).format(**fields)
    params = [fields["name"], fields["amount"], fields["course"], fields["date"]]
    status, pid, err = send_template(normalize_phone(student.phone), template,
                                     settings.WHATSAPP_TEMPLATE_LANG, params)
    return _log(status, err, body, template, pid)


# ------------------------------------------------------- automatic reminders
def reminder_plan(enrollment, today=None):
    """Decide whether this enrolment needs an automatic reminder today.
    Returns (dedupe_key, amount, due_date) or None."""
    today = today or date.today()
    st = due_status(enrollment, today)
    if st.balance <= 0 or st.due_date is None:
        return None
    offset_now = (today - st.due_date).days
    eligible = [o for o in settings.REMINDER_OFFSETS if o <= offset_now]
    if not eligible:
        return None
    stage = max(eligible)
    key = f"{st.key_prefix}:{stage}"
    ok_status = [MessageLog.Status.SENT, MessageLog.Status.DELIVERED, MessageLog.Status.READ,
                 MessageLog.Status.SIMULATED]
    sent = MessageLog.objects.filter(enrollment=enrollment, kind="FEE_REMINDER", status__in=ok_status)
    if sent.filter(dedupe_key=key).exists():
        return None
    gap_start = today - timedelta(days=settings.REMINDER_MIN_GAP_DAYS)
    if sent.filter(created_at__date__gt=gap_start).exists():
        return None
    amount = st.due_now if st.due_now > 0 else st.outstanding
    return key, amount, st.due_date


# --------------------------------------------------------------- webhook
STATUS_MAP = {"sent": MessageLog.Status.SENT, "delivered": MessageLog.Status.DELIVERED,
              "read": MessageLog.Status.READ, "failed": MessageLog.Status.FAILED}
RANK = {MessageLog.Status.SIMULATED: 0, MessageLog.Status.SENT: 1,
        MessageLog.Status.DELIVERED: 2, MessageLog.Status.READ: 3, MessageLog.Status.FAILED: 4}
OPT_OUT_WORDS = {"stop", "unsubscribe", "stop all"}


def handle_webhook(payload):
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for s in value.get("statuses", []):
                new = STATUS_MAP.get(s.get("status"))
                entry_log = MessageLog.objects.filter(provider_id=s.get("id", "")).first() if s.get("id") else None
                if entry_log and new and RANK[new] >= RANK.get(entry_log.status, 0):
                    entry_log.status = new
                    if new == MessageLog.Status.FAILED:
                        errs = s.get("errors") or [{}]
                        entry_log.error = (errs[0].get("title") or errs[0].get("message") or "Failed")[:500]
                    entry_log.save(update_fields=["status", "error", "updated_at"])
            for m in value.get("messages", []):
                body = ((m.get("text") or {}).get("body") or "").strip().lower()
                if body in OPT_OUT_WORDS:
                    idx = phone_index(m.get("from", ""))
                    if not idx:
                        continue
                    for stu in Student.objects.filter(phone_idx=idx):
                        stu.whatsapp_opt_out = True
                        stu.save(update_fields=["whatsapp_opt_out", "updated_at"])
                        log_action("UPDATE", stu, detail="Student opted out of WhatsApp (replied STOP)")
                    for ld in Lead.objects.filter(phone_idx=idx):
                        ld.whatsapp_opt_out = True
                        ld.save(update_fields=["whatsapp_opt_out", "updated_at"])
                        log_action("UPDATE", ld, detail="Lead opted out of WhatsApp (replied STOP)")


def run_automatic_reminders(dry_run=False, limit=None, user=None, today=None):
    """Send every reminder that is due today according to the schedule.
    Returns a list of (enrollment, amount, due_date, result) tuples."""
    from .services import pending_enrollments
    results = []
    for enr in pending_enrollments(today=today):
        plan = reminder_plan(enr, today)
        if not plan:
            continue
        key, amount, due = plan
        if limit is not None and len(results) >= limit:
            break
        if dry_run:
            results.append((enr, amount, due, "would send"))
            continue
        entry = send_fee_reminder(enr, user=user, dedupe_key=key, amount=amount, due_date=due)
        results.append((enr, amount, due, entry.get_status_display()))
    return results
