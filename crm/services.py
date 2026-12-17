"""Business rules. Views, the voice-command executor and the API all go through here."""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from config.crypto import normalize_phone, phone_index

from .models import Batch, Course, Enrollment, Installment, Lead, Payment, Student

ZERO = Decimal("0.00")


def to_decimal(value, field="Amount"):
    try:
        d = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, AttributeError):
        raise ValidationError(f"{field} must be a number.")
    return d.quantize(Decimal("0.01"))


# --------------------------------------------------------------------- dues
@dataclass
class DueStatus:
    balance: Decimal
    due_date: date | None       # date of the first unsettled instalment (or final due date)
    outstanding: Decimal        # amount still unpaid on that instalment
    due_now: Decimal            # amount that should already have been paid by today
    key_prefix: str             # for reminder de-duplication
    days_overdue: int | None    # negative = days until due


def due_status(enr, today=None, paid=None):
    today = today or date.today()
    paid = enr.paid if paid is None else paid
    balance = enr.net_fee - paid
    if balance <= 0:
        return DueStatus(ZERO, None, ZERO, ZERO, f"enr{enr.pk}", None)
    insts = list(enr.installments.all())
    due_date, outstanding, prefix = None, balance, f"enr{enr.pk}"
    if insts:
        cum = ZERO
        for inst in insts:
            cum += inst.amount
            if cum > paid:
                due_date, outstanding, prefix = inst.due_date, min(inst.amount, cum - paid), f"inst{inst.pk}"
                break
        due_now = max(ZERO, sum((i.amount for i in insts if i.due_date <= today), ZERO) - paid)
        if due_date is None and enr.due_date:  # plan fully covered but fee not fully paid
            due_date, outstanding = enr.due_date, balance
            if enr.due_date <= today:
                due_now = balance
    else:
        due_date = enr.due_date
        due_now = balance if (due_date and due_date <= today) else ZERO
    due_now = min(due_now, balance)
    days = (today - due_date).days if due_date else None
    return DueStatus(balance, due_date, outstanding, due_now, prefix, days)


def create_installment_plan(enrollment, count, first_due, every_days, label="Installment"):
    """Replace the plan with `count` equal instalments over the net fee."""
    if count < 1 or count > 24:
        raise ValidationError("Number of instalments must be between 1 and 24.")
    net = enrollment.net_fee
    each = (net / count).quantize(Decimal("0.01"))
    with transaction.atomic():
        enrollment.installments.all().delete()
        running = ZERO
        for i in range(count):
            amt = each if i < count - 1 else net - running
            running += amt
            Installment.objects.create(
                enrollment=enrollment, label=f"{label} {i + 1}",
                due_date=first_due + timedelta(days=every_days * i), amount=amt)


# ----------------------------------------------------------------- payments
@transaction.atomic
def record_payment(enrollment, amount, method, user, reference="", on=None, note=""):
    enrollment = Enrollment.objects.select_for_update().get(pk=enrollment.pk)
    amount = to_decimal(amount)
    if amount <= 0:
        raise ValidationError("Amount must be greater than zero.")
    if amount > enrollment.balance:
        raise ValidationError(f"Amount is more than the pending balance (Rs. {enrollment.balance:,.2f}).")
    return Payment.objects.create(
        enrollment=enrollment, amount=amount, method=method, reference=reference,
        date=on or date.today(), note=note, received_by=user)


# --------------------------------------------------------- leads & students
def find_students(name=None, phone=None):
    if phone:
        idx = phone_index(phone)
        return list(Student.objects.filter(phone_idx=idx)) if idx else []
    if name:
        return list(Student.objects.filter(full_name__icontains=name.strip())[:10])
    return []


def create_lead(name, phone, user, course=None, source=Lead.Source.OTHER, email="", notes=""):
    """Create a lead; if an open lead with the same phone exists, return it instead."""
    idx = phone_index(phone)
    if idx:
        existing = Lead.objects.filter(phone_idx=idx).exclude(status__in=[Lead.Status.LOST]).first()
        if existing:
            return existing, False
    lead = Lead.objects.create(
        name=name.strip(), phone=phone, course_interest=course, source=source,
        email=email, notes=notes, created_by=user, assigned_to=user if user and user.pk else None)
    return lead, True


def upsert_student(name, phone, user, email=""):
    idx = phone_index(phone)
    if idx:
        existing = Student.objects.filter(phone_idx=idx, full_name__iexact=name.strip()).first() \
            or Student.objects.filter(phone_idx=idx).first()
        if existing:
            return existing, False
    student = Student.objects.create(full_name=name.strip(), phone=phone, email=email, created_by=user)
    return student, True


def default_batch(course):
    return Batch.objects.filter(course=course, is_open=True).order_by("-start_date", "-id").first()


@transaction.atomic
def enroll(student, course, user, batch=None, total_fee=None, discount=ZERO, due_date=None, on=None):
    if Enrollment.objects.filter(student=student, course=course, status=Enrollment.Status.ACTIVE).exists():
        raise ValidationError(f"{student.full_name} is already enrolled in {course.name}.")
    fee = course.default_fee if total_fee in (None, "") else to_decimal(total_fee, "Fee")
    discount = to_decimal(discount or 0, "Discount")
    if fee < 0 or discount < 0 or discount > fee:
        raise ValidationError("Discount cannot be more than the fee.")
    enrollment = Enrollment.objects.create(
        student=student, course=course, batch=batch or default_batch(course),
        total_fee=fee, discount=discount, due_date=due_date,
        enrolled_on=on or date.today(), created_by=user)
    # close matching leads
    for lead in Lead.objects.filter(phone_idx=student.phone_idx).exclude(status=Lead.Status.ENROLLED):
        lead.status, lead.student = Lead.Status.ENROLLED, student
        lead.save()
    return enrollment


def resolve_course(text):
    """Match spoken/typed course text to a Course (exact → contains → fuzzy)."""
    import difflib
    if not text:
        return None
    t = text.strip().lower()
    courses = list(Course.objects.filter(is_active=True))
    for c in courses:
        if c.name.lower() == t:
            return c
    contains = [c for c in courses if t in c.name.lower() or c.name.lower() in t]
    if len(contains) == 1:
        return contains[0]
    if contains:
        return sorted(contains, key=lambda c: len(c.name))[0]
    names = {c.name.lower(): c for c in courses}
    close = difflib.get_close_matches(t, list(names), n=1, cutoff=0.6)
    return names[close[0]] if close else None


# ---------------------------------------------------------------- reporting
def pending_enrollments(search="", only_overdue=False, today=None):
    """Active enrolments with a balance, enriched with due information."""
    today = today or date.today()
    qs = (Enrollment.objects.with_balance()
          .filter(status=Enrollment.Status.ACTIVE, balance_db__gt=0)
          .select_related("student", "course")
          .prefetch_related("installments"))
    if search:
        qs = qs.filter(Q(student__full_name__icontains=search) | Q(course__name__icontains=search))
    rows = []
    for e in qs:
        st = due_status(e, today, paid=e.paid_db)
        e.due = st
        if only_overdue and not (st.due_now > 0):
            continue
        rows.append(e)
    rows.sort(key=lambda e: (e.due.due_date is None, e.due.due_date or date.max))
    return rows
