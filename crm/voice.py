"""Voice / text commands.

Pipeline:  speech-to-text (browser)  ->  parse (LLM or rules)  ->  resolve & validate
           ->  confirmation card shown to the user  ->  execute.

The language model NEVER touches the database. It only turns a sentence into a
small JSON request; everything is validated by `resolve()` against real records,
checked against the user's role, shown for confirmation, and only then executed.
"""
import json
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal

import requests
from django.conf import settings
from django.core.exceptions import ValidationError

from config.crypto import mask_phone, normalize_phone, phone_index

from . import services, whatsapp
from .models import Course, Enrollment, Lead, Payment

log = logging.getLogger(__name__)

ACTIONS = {
    "add_lead": {
        "label": "Add a new lead", "perm": "leads.edit",
        "fields": [("name", "Name"), ("phone", "Phone"), ("course", "Course interest"),
                   ("source", "Source"), ("email", "Email")],
    },
    "enroll_student": {
        "label": "Enrol a student in a course", "perm": "enroll",
        "fields": [("name", "Name"), ("phone", "Phone"), ("course", "Course"),
                   ("total_fee", "Fee (blank = course fee)"), ("discount", "Discount")],
    },
    "record_payment": {
        "label": "Record a fee payment", "perm": "fees.edit",
        "fields": [("student", "Student name"), ("phone", "Phone (if several match)"),
                   ("course", "Course (if several)"), ("amount", "Amount (Rs.)"), ("method", "Method")],
    },
    "send_reminder": {
        "label": "Send a WhatsApp fee reminder", "perm": "reminders",
        "fields": [("student", "Student name"), ("phone", "Phone (if several match)"),
                   ("course", "Course (if several)")],
    },
    "lookup_dues": {
        "label": "Check pending fees", "perm": "fees.view",
        "fields": [("student", "Student name"), ("phone", "Phone (if several match)")],
    },
}

SYSTEM_PROMPT = """You convert a spoken or typed instruction from staff of a training institute into JSON.
Reply with ONE JSON object and nothing else: {{"action": "<action>", "params": {{...}}}}

Allowed actions and params (all values are strings; omit what was not said):
- add_lead: name, phone, course, source (facebook|instagram|tiktok|whatsapp|website|walkin|referral), email
- enroll_student: name, phone, course, total_fee, discount      (e.g. "add Ram as new enrollment in digital marketing")
- record_payment: student, phone, course, amount, method (cash|esewa|khalti|fonepay|bank|cheque|connectips)
- send_reminder: student, phone, course
- lookup_dues: student, phone
- unknown: if the instruction matches none of these.

Rules: copy names exactly as spoken; write phone numbers as digits only (convert spoken digits);
amounts as plain numbers; never invent values; do not add fields that were not mentioned.
Known courses: {courses}
"""


# ------------------------------------------------------------------- parsing
def _extract_json(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("No JSON in model reply")
    return json.loads(text[start:end + 1])


def _llm_parse(transcript):
    courses = ", ".join(Course.objects.filter(is_active=True).values_list("name", flat=True)) or "none yet"
    system = SYSTEM_PROMPT.format(courses=courses)
    provider = settings.VOICE_LLM_PROVIDER
    if provider == "gemini" and settings.GEMINI_API_KEY:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings.GEMINI_MODEL}:generateContent"
        r = requests.post(url, timeout=20, headers={"x-goog-api-key": settings.GEMINI_API_KEY}, json={
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": transcript}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
        })
        r.raise_for_status()
        return _extract_json(r.json()["candidates"][0]["content"]["parts"][0]["text"])
    if provider == "anthropic" and settings.ANTHROPIC_API_KEY:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=20, headers={
            "x-api-key": settings.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01"}, json={
            "model": settings.ANTHROPIC_MODEL, "max_tokens": 400, "system": system,
            "messages": [{"role": "user", "content": transcript}],
        })
        r.raise_for_status()
        return _extract_json(r.json()["content"][0]["text"])
    raise RuntimeError("LLM provider not configured")


PHONE_RE = re.compile(r"(?:\+?977[\s-]?)?\b9[678]\d[\s-]?\d{3}[\s-]?\d{4}\b")
METHOD_RE = re.compile(r"\s+(?:by|via|through|using|in)\s+(cash|e-?sewa|khalti|fone\s?pay|bank|cheque|check|connect\s?ips)\b", re.I)
COURSE_RE = re.compile(r"\s+(?:for|in|into|to|interested in)\s+(?:the\s+)?(?P<c>.+?)(?:\s+(?:course|class|batch|program))?\s*$", re.I)
SOURCES = {"facebook": "FACEBOOK", "instagram": "INSTAGRAM", "tiktok": "TIKTOK", "whatsapp": "WHATSAPP",
           "website": "WEBSITE", "walk": "WALKIN", "referral": "REFERRAL", "referred": "REFERRAL"}


def _source_code(text):
    t = (text or "").lower()
    for k, v in SOURCES.items():
        if k in t:
            return v
    return ""


def _clean_name(s):
    s = re.sub(r"^(?:for|of|a|an|new|the|student|lead)\s+", "", (s or "").strip(), flags=re.I)
    s = re.sub(r"^(?:for|of|a|an|new|the|student|lead)\s+", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" ,.-")


def rules_parse(transcript):
    """Simple English fallback parser (no external service)."""
    t = " ".join(transcript.strip().split())
    t = re.sub(r"[.?!]+$", "", t)
    phone_m = PHONE_RE.search(t)
    phone = normalize_phone(phone_m.group(0)) if phone_m else ""
    if phone_m:
        t = (t[:phone_m.start()] + " " + t[phone_m.end():]).strip()
    t = re.sub(r"\b(?:phone(?:\s+number)?|mobile|number|contact|whatsapp|with)\b\s*(?:is|:)?\s*$", "", t, flags=re.I).strip()
    t = re.sub(r"\b(?:phone(?:\s+number)?|mobile|number|contact)\s*(?:is|:)?\s+", "", t, flags=re.I).strip()
    low = t.lower()

    if re.search(r"\bremind", low):
        m = re.search(r"\b(?:to|for)\s+(.+?)$", t, re.I)
        return {"action": "send_reminder", "params": {"student": _clean_name(m.group(1)) if m else "", "phone": phone}}

    paying = re.search(r"\b(received|receive|payment|paid|collected|collect)\b", low)
    amount_m = re.search(r"(?:rs\.?\s*|npr\s*)?(\d[\d,]*(?:\.\d+)?)\s*(?:rs|rupees|npr)?", t, re.I)
    if paying and amount_m:
        method = ""
        mm = METHOD_RE.search(t)
        if mm:
            method, t = mm.group(1), t[:mm.start()] + t[mm.end():]
        name = ""
        m = re.search(r"\bfrom\s+(.+?)$", t, re.I) or re.search(r"\bfor\s+(.+?)$", t, re.I) \
            or re.search(r"^(.+?)\s+(?:has\s+)?paid\b", t, re.I)
        if m:
            name = _clean_name(m.group(1))
        return {"action": "record_payment", "params": {
            "student": name, "phone": phone, "amount": amount_m.group(1).replace(",", ""), "method": method}}

    if re.search(r"\b(pending|dues?|balance|owe|owes|outstanding|how much)\b", low):
        m = re.search(r"\bdoes\s+(.+?)\s+owe", t, re.I) or re.search(r"\b(?:for|of)\s+(.+?)$", t, re.I)
        return {"action": "lookup_dues", "params": {"student": _clean_name(m.group(1)) if m else "", "phone": phone}}

    course = ""
    is_lead = re.search(r"\blead\b", low)
    is_enroll = re.search(r"\b(enrol{1,2}(?:ment)?|register|admit|admission|student)\b", low)
    source = ""
    if is_lead:
        sm = re.search(r"\s+(?:from|via|through|on)\s+(facebook|instagram|tiktok|whatsapp|website|walk-?in|referral)\b", t, re.I)
        if sm:
            source, t = sm.group(1), t[:sm.start()] + t[sm.end():]
    fee = discount = ""
    if not is_lead:
        dm = re.search(r"\b(?:with\s+)?discount\s+(?:of\s+)?(?:rs\.?\s*)?(\d[\d,]*)", t, re.I)
        if dm:
            discount, t = dm.group(1).replace(",", ""), t[:dm.start()] + t[dm.end():]
        fm = re.search(r"\b(?:with\s+)?fee\s+(?:of\s+|is\s+)?(?:rs\.?\s*)?(\d[\d,]*)", t, re.I)
        if fm:
            fee, t = fm.group(1).replace(",", ""), t[:fm.start()] + t[fm.end():]
        t = re.sub(r"(?:\s+(?:with|and))+\s*$", "", t.strip(), flags=re.I)
    cm = COURSE_RE.search(t)
    if cm and (is_lead or is_enroll or re.match(r"^add\b", low)):
        course, t = cm.group("c").strip(), t[:cm.start()]
        course = re.sub(r"(?:\s+(?:with|and))+$", "", course, flags=re.I)
    if is_lead:
        if not source:
            for k, v in SOURCES.items():
                if k in low:
                    source = v
        source = _source_code(source)
        m = re.search(r"\b(?:add|create|register)\s+(.+?)\s+as\s+(?:a\s+)?(?:new\s+)?lead\b", t, re.I) \
            or re.search(r"\blead\s+(?:named\s+)?(.+?)$", t, re.I) \
            or re.search(r"\b(?:add|create)\s+(.+?)$", t, re.I)
        return {"action": "add_lead", "params": {
            "name": _clean_name(m.group(1)) if m else "", "phone": phone, "course": course, "source": source}}
    if is_enroll or course:
        m = re.search(r"\b(?:enrol{1,2}(?:ment)?|register|admit|add)\s+(.+?)(?:\s+(?:as|to|with)\b.*)?$", t, re.I)
        return {"action": "enroll_student", "params": {
            "name": _clean_name(m.group(1)) if m else "", "phone": phone, "course": course,
            "total_fee": fee, "discount": discount}}
    return {"action": "unknown", "params": {}}


def parse(transcript):
    """Returns (parsed_dict, engine). Falls back to rules if the LLM is unavailable."""
    if settings.VOICE_LLM_PROVIDER in ("gemini", "anthropic"):
        try:
            data = _llm_parse(transcript)
            if isinstance(data, dict) and data.get("action") in list(ACTIONS) + ["unknown"]:
                params = data.get("params") or {}
                data["params"] = {k: str(v) for k, v in params.items() if v not in (None, "")}
                return data, settings.VOICE_LLM_PROVIDER
        except Exception as exc:  # network, quota, bad JSON ...
            log.warning("Voice LLM parse failed (%s); using rules", exc.__class__.__name__)
    return rules_parse(transcript), "rules"


# ------------------------------------------------------------- resolve/plan
@dataclass
class Plan:
    action: str
    ok: bool = False
    summary: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    data: dict = field(default_factory=dict)

    def preview(self):
        spec = ACTIONS.get(self.action, {})
        return {
            "action": self.action, "label": spec.get("label", "Not understood"),
            "ok": self.ok and not self.errors, "summary": self.summary,
            "warnings": self.warnings, "errors": self.errors,
            "fields": [{"key": k, "label": lbl, "value": self.data.get("raw", {}).get(k, "")}
                       for k, lbl in spec.get("fields", [])],
        }


METHOD_WORDS = [("esewa", "ESEWA"), ("e-sewa", "ESEWA"), ("khalti", "KHALTI"), ("fone", "FONEPAY"),
                ("connect", "CONNECTIPS"), ("bank", "BANK"), ("cheque", "CHEQUE"), ("check", "CHEQUE"),
                ("cash", "CASH")]


def _method(text):
    t = (text or "").lower().replace(" ", "")
    for word, code in METHOD_WORDS:
        if word in t:
            return code
    return "CASH"


def _source(text):
    t = (text or "").lower()
    for k, v in SOURCES.items():
        if k in t:
            return v
    return Lead.Source.OTHER


def _find_enrollment(plan, p, only_with_balance=True):
    """Resolve student (+course) to exactly one enrolment, or add an error."""
    name, phone = (p.get("student") or p.get("name") or "").strip(), p.get("phone", "")
    if not name and not phone:
        plan.errors.append("Which student? Say or type the student's name.")
        return None
    students = services.find_students(name=name, phone=phone)
    if not students:
        plan.errors.append(f"No student found for '{name or phone}'.")
        return None
    if len(students) > 1:
        plan.errors.append("Several students match that name. Add the phone number to pick one.")
        return None
    student = students[0]
    plan.data["student"] = student
    qs = Enrollment.objects.with_balance().filter(student=student, status=Enrollment.Status.ACTIVE).select_related("course")
    if only_with_balance:
        qs = qs.filter(balance_db__gt=0)
    enrollments = list(qs)
    if p.get("course"):
        course = services.resolve_course(p["course"])
        enrollments = [e for e in enrollments if course and e.course_id == course.id]
    if not enrollments:
        plan.errors.append(f"{student.full_name} has no enrolment with pending fees" +
                           (f" for '{p['course']}'." if p.get("course") else "."))
        return None
    if len(enrollments) > 1:
        plan.errors.append(f"{student.full_name} has pending fees in several courses ("
                           + ", ".join(e.course.name for e in enrollments) + "). Say which course.")
        return None
    return enrollments[0]


def resolve(action, params, user):
    """Validate a command against real data and the user's role. Never writes."""
    plan = Plan(action=action)
    p = {k: (str(v).strip() if v is not None else "") for k, v in (params or {}).items()}
    plan.data["raw"] = p
    spec = ACTIONS.get(action)
    if not spec:
        plan.errors.append("Sorry, I did not understand. Try: “Add Ram Shrestha as new enrolment in Digital Marketing”.")
        return plan
    if not user.has_crm_perm(spec["perm"]):
        plan.errors.append("Your role is not allowed to do this.")
        return plan

    if action == "add_lead":
        if not p.get("name"):
            plan.errors.append("Name is missing.")
        if not normalize_phone(p.get("phone", "")):
            plan.errors.append("Phone number is missing.")
        course = services.resolve_course(p["course"]) if p.get("course") else None
        if p.get("course") and not course:
            plan.warnings.append(f"Course '{p['course']}' was not found; the lead will be saved without a course.")
        plan.data.update(course=course, source=_source(p.get("source")))
        if not plan.errors:
            plan.summary = [f"Add lead: {p['name']} ({mask_phone(p['phone'])})",
                            f"Interested in: {course.name if course else '—'}",
                            f"Source: {Lead.Source(plan.data['source']).label}"]
            idx = phone_index(p["phone"])
            if Lead.objects.filter(phone_idx=idx).exclude(status=Lead.Status.LOST).exists():
                plan.warnings.append("A lead with this phone number already exists; no duplicate will be created.")
        plan.ok = True

    elif action == "enroll_student":
        if not p.get("name"):
            plan.errors.append("Name is missing.")
        if not normalize_phone(p.get("phone", "")):
            plan.errors.append("Phone number is missing (needed for WhatsApp fee reminders).")
        course = services.resolve_course(p.get("course"))
        if not course:
            names = ", ".join(Course.objects.filter(is_active=True).values_list("name", flat=True))
            plan.errors.append(f"Course '{p.get('course', '')}' was not found. Available: {names or 'none — add courses first'}.")
        try:
            fee = services.to_decimal(p["total_fee"], "Fee") if p.get("total_fee") else (course.default_fee if course else None)
            discount = services.to_decimal(p.get("discount") or 0, "Discount")
            if fee is not None and (discount < 0 or discount > fee):
                plan.errors.append("Discount cannot be more than the fee.")
        except ValidationError as e:
            plan.errors.append(e.messages[0])
            fee, discount = None, Decimal("0")
        plan.data.update(course=course, fee=fee, discount=discount)
        if not plan.errors:
            existing = services.find_students(phone=p["phone"])
            if existing and Enrollment.objects.filter(student=existing[0], course=course, status="ACTIVE").exists():
                plan.errors.append(f"{existing[0].full_name} is already enrolled in {course.name}.")
            if existing:
                plan.warnings.append(f"A student with this phone already exists ({existing[0].full_name}); that record will be used.")
            if fee == 0:
                plan.warnings.append("The course fee is Rs. 0. Set a fee here or on the course.")
            batch = services.default_batch(course)
            plan.summary = [f"Enrol {p['name']} ({mask_phone(p['phone'])}) in {course.name}",
                            f"Fee: Rs. {fee:,.2f}   Discount: Rs. {discount:,.2f}   Net: Rs. {fee - discount:,.2f}",
                            f"Batch: {batch.name if batch else 'none open yet'}"]
        plan.ok = True

    elif action == "record_payment":
        enr = _find_enrollment(plan, p)
        try:
            amount = services.to_decimal(p.get("amount", ""), "Amount")
            if amount <= 0:
                plan.errors.append("Amount must be greater than zero.")
        except ValidationError as e:
            plan.errors.append(e.messages[0]); amount = None
        if enr and amount and amount > enr.balance_db:
            plan.errors.append(f"Amount is more than the pending balance (Rs. {enr.balance_db:,.2f}).")
        plan.data.update(enrollment=enr, amount=amount, method=_method(p.get("method")))
        if enr and not plan.errors:
            plan.summary = [f"Record Rs. {amount:,.2f} ({Payment.Method(plan.data['method']).label}) from {enr.student.full_name}",
                            f"Course: {enr.course.name}",
                            f"Balance after payment: Rs. {enr.balance_db - amount:,.2f}"]
        plan.ok = True

    elif action == "send_reminder":
        enr = _find_enrollment(plan, p)
        plan.data["enrollment"] = enr
        if enr:
            if enr.student.whatsapp_opt_out:
                plan.errors.append(f"{enr.student.full_name} has opted out of WhatsApp messages.")
            else:
                st = services.due_status(enr)
                amt = st.due_now if st.due_now > 0 else st.balance
                plan.summary = [f"Send WhatsApp fee reminder to {enr.student.full_name} ({mask_phone(enr.student.phone)})",
                                f"Course: {enr.course.name}   Amount: Rs. {amt:,.2f}"]
                if not whatsapp.is_configured():
                    plan.warnings.append("WhatsApp is not configured yet, so this will be simulated (logged, not sent).")
        plan.ok = True

    elif action == "lookup_dues":
        name, phone = p.get("student", ""), p.get("phone", "")
        if not name and not phone:
            plan.errors.append("Which student? Say or type the student's name.")
        else:
            students = services.find_students(name=name, phone=phone)
            if not students:
                plan.errors.append(f"No student found for '{name or phone}'.")
            elif len(students) > 1:
                plan.errors.append("Several students match that name. Add the phone number to pick one.")
            else:
                plan.data["student"] = students[0]
        plan.ok = True
    return plan


def execute(plan, user):
    """Carry out a validated plan. Returns (message, url_name_or_None, url_arg)."""
    d, p = plan.data, plan.data["raw"]
    if plan.action == "add_lead":
        lead, created = services.create_lead(p["name"], p["phone"], user, course=d["course"],
                                             source=d["source"], email=p.get("email", ""))
        msg = f"Lead added: {lead.name}." if created else f"{lead.name} is already in your leads."
        return msg, "crm:lead_detail", lead.pk
    if plan.action == "enroll_student":
        student, _ = services.upsert_student(p["name"], p["phone"], user, p.get("email", ""))
        enr = services.enroll(student, d["course"], user, total_fee=d["fee"], discount=d["discount"])
        return f"{student.full_name} is now enrolled in {enr.course.name}. Net fee Rs. {enr.net_fee:,.2f}.", \
            "crm:enrollment_detail", enr.pk
    if plan.action == "record_payment":
        pay = services.record_payment(d["enrollment"], d["amount"], d["method"], user, note="Entered by voice command")
        return f"Payment recorded: receipt {pay.receipt_no}, Rs. {pay.amount:,.2f}.", "crm:enrollment_detail", pay.enrollment_id
    if plan.action == "send_reminder":
        entry = whatsapp.send_fee_reminder(d["enrollment"], user=user)
        return f"Reminder {entry.get_status_display().lower()} for {d['enrollment'].student.full_name}.", \
            "crm:enrollment_detail", d["enrollment"].pk
    if plan.action == "lookup_dues":
        student = d["student"]
        lines = []
        for e in Enrollment.objects.with_balance().filter(student=student, status="ACTIVE").select_related("course"):
            lines.append(f"{e.course.name}: pending Rs. {e.balance_db:,.2f} of Rs. {e.net_fee_db:,.2f}")
        return (f"{student.full_name} – " + ("; ".join(lines) if lines else "no active enrolments.")), \
            "crm:student_detail", student.pk
    raise ValidationError("Unsupported action")
