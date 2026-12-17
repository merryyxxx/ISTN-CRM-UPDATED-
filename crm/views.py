import csv
import hashlib
import re
import hmac
import json
from datetime import date, timedelta
from decimal import Decimal
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from config.crypto import phone_index

from . import services, voice, whatsapp
from .audit import log_action
from .forms import (EnrollmentForm, ExpenseForm, InstallmentPlanForm, LeadForm, LeadNoteForm,
                    PaymentForm, StudentForm, VoidForm)
from .models import (AuditLog, Course, Enrollment, Expense, Lead, LeadNote, MessageLog, Payment,
                     Student, VoiceCommand)

User = get_user_model()
ZERO = Decimal("0.00")


def perm_required(perm):
    def deco(view):
        @wraps(view)
        @login_required
        def wrapper(request, *a, **kw):
            if not request.user.has_crm_perm(perm):
                raise PermissionDenied
            return view(request, *a, **kw)
        return wrapper
    return deco


def paginate(request, qs, per=25):
    page = Paginator(qs, per).get_page(request.GET.get("page"))
    q = request.GET.copy()
    q.pop("page", None)
    return page, q.urlencode()


def form_page(request, form, title, back, extra=None, submit="Save"):
    ctx = {"form": form, "title": title, "back_url": back, "submit": submit}
    ctx.update(extra or {})
    return render(request, "crm/form.html", ctx)


def csv_safe(v):
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


# --------------------------------------------------------------- dashboard
@login_required
def dashboard(request):
    u, today = request.user, date.today()
    month_start = today.replace(day=1)
    ctx = {"today": today}
    if u.has_crm_perm("leads.view"):
        open_leads = Lead.objects.exclude(status__in=["ENROLLED", "LOST"])
        ctx["lead_counts"] = {s: Lead.objects.filter(status=s).count() for s, _ in Lead.Status.choices}
        ctx["new_leads_week"] = Lead.objects.filter(created_at__date__gte=today - timedelta(days=7)).count()
        ctx["followups"] = open_leads.filter(next_followup__lte=today).select_related("course_interest").order_by("next_followup")[:8]
        ctx["followups_count"] = open_leads.filter(next_followup__lte=today).count()
        by_source = (Lead.objects.filter(created_at__date__gte=month_start)
                     .values("source").annotate(n=Count("id"), won=Count("id", filter=Q(status="ENROLLED"))).order_by("-n"))
        ctx["by_source"] = [{"label": Lead.Source(r["source"]).label, **r} for r in by_source]
    if u.has_crm_perm("students.view"):
        ctx["active_students"] = Student.objects.filter(status="ACTIVE").count()
    if u.has_crm_perm("fees.view"):
        rows = services.pending_enrollments(today=today)
        overdue = [e for e in rows if e.due.due_now > 0]
        ctx["pending_total"] = sum((e.balance_db for e in rows), ZERO)
        ctx["overdue_total"] = sum((e.due.due_now for e in overdue), ZERO)
        ctx["overdue_count"] = len(overdue)
        ctx["overdue_rows"] = sorted(overdue, key=lambda e: e.due.due_date or today)[:8]
        ctx["collected_month"] = Payment.objects.filter(is_void=False, date__gte=month_start).aggregate(
            s=Coalesce(Sum("amount"), Value(ZERO)))["s"]
        ctx["recent_payments"] = Payment.objects.filter(is_void=False).select_related(
            "enrollment__student", "enrollment__course")[:6]
    if u.has_crm_perm("finance.view"):
        ctx["expenses_month"] = Expense.objects.filter(date__gte=month_start).aggregate(
            s=Coalesce(Sum("amount"), Value(ZERO)))["s"]
        ctx["net_month"] = ctx.get("collected_month", ZERO) - ctx["expenses_month"]
    if not Course.objects.exists():
        ctx["needs_courses"] = True
    return render(request, "crm/dashboard.html", ctx)


# ------------------------------------------------------------------- leads
@perm_required("leads.view")
def lead_list(request):
    qs = Lead.objects.select_related("course_interest", "assigned_to")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(phone_idx=phone_index(q) if len(q) >= 9 else "-"))
    for key, field in (("status", "status"), ("source", "source"), ("course", "course_interest_id"),
                       ("assigned", "assigned_to_id")):
        val = request.GET.get(key)
        if val:
            qs = qs.filter(**{field: val})
    if request.GET.get("followup") == "due":
        qs = qs.exclude(status__in=["ENROLLED", "LOST"]).filter(next_followup__lte=date.today())
    page, qstr = paginate(request, qs)
    return render(request, "crm/lead_list.html", {
        "page": page, "qstr": qstr, "statuses": Lead.Status.choices, "sources": Lead.Source.choices,
        "courses": Course.objects.all(), "users": User.objects.filter(is_active=True), "f": request.GET,
        "today": date.today()})


@perm_required("leads.edit")
def lead_new(request):
    form = LeadForm(request.POST or None, initial={"assigned_to": request.user.pk})
    if request.method == "POST" and form.is_valid():
        lead = form.save(commit=False)
        lead.created_by = request.user
        lead.save()
        messages.success(request, f"Lead “{lead.name}” added.")
        return redirect("crm:lead_detail", pk=lead.pk)
    return form_page(request, form, "New lead", reverse("crm:lead_list"))


@perm_required("leads.view")
def lead_detail(request, pk):
    lead = get_object_or_404(Lead.objects.select_related("course_interest", "assigned_to", "student"), pk=pk)
    return render(request, "crm/lead_detail.html", {
        "lead": lead, "note_form": LeadNoteForm(), "statuses": Lead.Status.choices})


@perm_required("leads.edit")
def lead_edit(request, pk):
    lead = get_object_or_404(Lead, pk=pk)
    form = LeadForm(request.POST or None, instance=lead)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Lead updated.")
        return redirect("crm:lead_detail", pk=lead.pk)
    return form_page(request, form, f"Edit lead – {lead.name}", reverse("crm:lead_detail", args=[pk]))


@perm_required("leads.edit")
@require_POST
def lead_note(request, pk):
    lead = get_object_or_404(Lead, pk=pk)
    form = LeadNoteForm(request.POST)
    if form.is_valid():
        LeadNote.objects.create(lead=lead, text=form.cleaned_data["text"], created_by=request.user)
        if form.cleaned_data.get("next_followup"):
            lead.next_followup = form.cleaned_data["next_followup"]
        if lead.status == Lead.Status.NEW:
            lead.status = Lead.Status.CONTACTED
        lead.save()
        messages.success(request, "Note added.")
    else:
        messages.error(request, "Please write a note first.")
    return redirect("crm:lead_detail", pk=pk)


@perm_required("leads.edit")
@require_POST
def lead_status(request, pk):
    lead = get_object_or_404(Lead, pk=pk)
    new = request.POST.get("status")
    if new in dict(Lead.Status.choices):
        lead.status = new
        lead.save()
        messages.success(request, f"Marked as {lead.get_status_display().lower()}.")
    return redirect("crm:lead_detail", pk=pk)


@perm_required("enroll")
@require_POST
def lead_convert(request, pk):
    lead = get_object_or_404(Lead, pk=pk)
    student, created = services.upsert_student(lead.name, lead.phone, request.user, lead.email)
    lead.student = student
    lead.save()
    messages.success(request, f"{student.full_name} is now a student record. Choose the course to finish enrolling.")
    url = reverse("crm:enrollment_new", args=[student.pk])
    if lead.course_interest_id:
        url += f"?course={lead.course_interest_id}"
    return redirect(url)


# ---------------------------------------------------------------- students
MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


def _month_tabs():
    """One entry per month that has enrolments, newest first."""
    out = []
    qs = (Enrollment.objects.annotate(m=TruncMonth("enrolled_on")).values("m")
          .annotate(n=Count("id")).order_by("-m"))
    for r in qs:
        m = r["m"]
        if m is None:
            continue
        m = m.date() if hasattr(m, "date") else m
        out.append({"key": f"{m:%Y-%m}", "label": f"{m:%b %Y}", "n": r["n"]})
    return out


@perm_required("students.view")
def student_list(request):
    tabs = _month_tabs()
    month = request.GET.get("month", "")
    if month != "all" and not any(t["key"] == month for t in tabs):
        month = tabs[0]["key"] if tabs else "all"        # open on the newest month
    q = request.GET.get("q", "").strip()
    digits = "".join(ch for ch in q if ch.isdigit())
    phone_match = phone_index(q) if len(digits) >= 9 else "-"
    ctx = {"tabs": tabs, "month": month, "courses": Course.objects.all(), "f": request.GET,
           "all_count": Student.objects.count()}
    if month == "all":
        qs = Student.objects.all()
        if q:
            qs = qs.filter(Q(full_name__icontains=q) | Q(phone_idx=phone_match))
        if request.GET.get("status"):
            qs = qs.filter(status=request.GET["status"])
        if request.GET.get("course"):
            qs = qs.filter(enrollments__course_id=request.GET["course"], enrollments__status="ACTIVE").distinct()
        page, qstr = paginate(request, qs)
        ctx.update(page=page, qstr=qstr, statuses=Student.Status.choices, mode="all")
        return render(request, "crm/student_list.html", ctx)

    year, mon = (int(x) for x in MONTH_RE.match(month).groups())
    qs = (Enrollment.objects.with_balance().filter(enrolled_on__year=year, enrolled_on__month=mon)
          .select_related("student", "course", "batch"))
    if q:
        qs = qs.filter(Q(student__full_name__icontains=q) | Q(student__phone_idx=phone_match)
                       | Q(course__name__icontains=q))
    if request.GET.get("course"):
        qs = qs.filter(course_id=request.GET["course"])
    if request.GET.get("status"):
        qs = qs.filter(status=request.GET["status"])
    if request.GET.get("fee") == "pending":
        qs = qs.filter(balance_db__gt=0)
    elif request.GET.get("fee") == "paid":
        qs = qs.filter(balance_db__lte=0)
    rows = list(qs.order_by("student__full_name", "id"))
    active = [e for e in rows if e.status != "DROPPED"]
    ctx.update(
        mode="month", label=f"{date(year, mon, 1):%B %Y}", statuses=Enrollment.Status.choices,
        n_rows=len(rows), n_students=len({e.student_id for e in rows}),
        n_dropped=len(rows) - len(active),
        sum_fee=sum((e.net_fee_db for e in active), ZERO), sum_paid=sum((e.paid_db for e in active), ZERO),
        sum_pending=sum((e.balance_db for e in active if e.balance_db > 0), ZERO))
    page, qstr = paginate(request, rows, 100)
    ctx.update(page=page, qstr=qstr)
    return render(request, "crm/student_list.html", ctx)


@perm_required("students.edit")
def student_new(request):
    form = StudentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        s = form.save(commit=False)
        s.created_by = request.user
        s.save()
        messages.success(request, f"{s.full_name} added.")
        return redirect("crm:student_detail", pk=s.pk)
    return form_page(request, form, "New student", reverse("crm:student_list"))


@perm_required("students.view")
def student_detail(request, pk):
    student = get_object_or_404(Student, pk=pk)
    log_action("VIEW", student)
    enrollments = Enrollment.objects.with_balance().filter(student=student).select_related("course", "batch")
    return render(request, "crm/student_detail.html", {
        "student": student, "enrollments": enrollments,
        "messages_log": student.messages.all()[:10], "leads": student.source_leads.all()})


@perm_required("students.edit")
def student_edit(request, pk):
    student = get_object_or_404(Student, pk=pk)
    form = StudentForm(request.POST or None, instance=student)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Student updated.")
        return redirect("crm:student_detail", pk=pk)
    return form_page(request, form, f"Edit – {student.full_name}", reverse("crm:student_detail", args=[pk]))


# ------------------------------------------------------------- enrolments
@perm_required("enroll")
def enrollment_new(request, student_pk):
    student = get_object_or_404(Student, pk=student_pk)
    initial = {}
    if request.GET.get("course"):
        c = Course.objects.filter(pk=request.GET["course"]).first()
        if c:
            initial = {"course": c.pk, "total_fee": c.default_fee}
    form = EnrollmentForm(request.POST or None, student=student, initial=initial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            e = form.save(commit=False)
            e.student, e.created_by = student, request.user
            e.save()
            for lead in Lead.objects.filter(phone_idx=student.phone_idx).exclude(status="ENROLLED"):
                lead.status, lead.student = "ENROLLED", student
                lead.save()
        messages.success(request, f"{student.full_name} enrolled in {e.course.name}. Add an installment plan or record a payment next.")
        return redirect("crm:enrollment_detail", pk=e.pk)
    fees = {str(c.pk): str(c.default_fee) for c in Course.objects.all()}
    return form_page(request, form, f"Enrol {student.full_name}", reverse("crm:student_detail", args=[student.pk]),
                     extra={"course_fees": fees}, submit="Enrol student")


@perm_required("fees.view")
def enrollment_detail(request, pk):
    e = get_object_or_404(Enrollment.objects.with_balance().select_related("student", "course", "batch"), pk=pk)
    st = services.due_status(e, paid=e.paid_db)
    return render(request, "crm/enrollment_detail.html", {
        "e": e, "due": st, "installments": e.installments.all(), "payments": e.payments.all(),
        "messages_log": e.messages.all()[:10], "today": date.today(),
        "whatsapp_ready": whatsapp.is_configured()})


@perm_required("enroll")
def enrollment_edit(request, pk):
    e = get_object_or_404(Enrollment, pk=pk)
    form = EnrollmentForm(request.POST or None, instance=e)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Enrolment updated.")
        return redirect("crm:enrollment_detail", pk=pk)
    return form_page(request, form, f"Edit enrolment – {e.student.full_name}", reverse("crm:enrollment_detail", args=[pk]),
                     extra={"course_fees": {}})


@perm_required("fees.edit")
def installment_plan(request, pk):
    e = get_object_or_404(Enrollment, pk=pk)
    form = InstallmentPlanForm(request.POST or None, initial={"first_due": date.today() + timedelta(days=30)})
    if request.method == "POST" and form.is_valid():
        try:
            services.create_installment_plan(e, form.cleaned_data["count"], form.cleaned_data["first_due"],
                                             form.cleaned_data["every_days"])
            log_action("UPDATE", e, detail="Installment plan replaced")
            messages.success(request, "Installment plan created.")
            return redirect("crm:enrollment_detail", pk=pk)
        except ValidationError as exc:
            form.add_error(None, exc)
    return form_page(request, form, f"Installment plan – {e.student.full_name}", reverse("crm:enrollment_detail", args=[pk]),
                     extra={"note": f"Splits the net fee of Rs. {e.net_fee:,.2f} into equal installments. Creating a plan replaces any existing one."},
                     submit="Create plan")


@perm_required("fees.edit")
def payment_new(request, pk):
    e = get_object_or_404(Enrollment, pk=pk)
    if e.balance <= 0:
        messages.info(request, "This enrolment is fully paid.")
        return redirect("crm:enrollment_detail", pk=pk)
    form = PaymentForm(request.POST or None, enrollment=e)
    if request.method == "POST" and form.is_valid():
        try:
            pay = services.record_payment(e, form.cleaned_data["amount"], form.cleaned_data["method"], request.user,
                                          form.cleaned_data["reference"], form.cleaned_data["date"], form.cleaned_data["note"])
            messages.success(request, f"Payment recorded. Receipt {pay.receipt_no}.")
            return redirect("crm:receipt", pk=pay.pk)
        except ValidationError as exc:
            form.add_error("amount", exc)
    return form_page(request, form, f"Record payment – {e.student.full_name}", reverse("crm:enrollment_detail", args=[pk]),
                     extra={"note": f"{e.course.name} · net fee Rs. {e.net_fee:,.2f} · paid Rs. {e.paid:,.2f}"},
                     submit="Record payment")


@perm_required("fees.view")
def receipt(request, pk):
    p = get_object_or_404(Payment.objects.select_related("enrollment__student", "enrollment__course", "received_by"), pk=pk)
    log_action("VIEW", p)
    return render(request, "crm/receipt.html", {"p": p, "e": p.enrollment, "balance": p.enrollment.balance})


@perm_required("fees.edit")
def payment_void(request, pk):
    p = get_object_or_404(Payment, pk=pk)
    form = VoidForm(request.POST or None)
    if p.is_void:
        messages.info(request, "This payment is already void.")
        return redirect("crm:enrollment_detail", pk=p.enrollment_id)
    if request.method == "POST" and form.is_valid():
        p.is_void, p.void_reason = True, form.cleaned_data["reason"]
        p.save()
        messages.success(request, f"Receipt {p.receipt_no} voided. The amount is back in the student's balance.")
        return redirect("crm:enrollment_detail", pk=p.enrollment_id)
    return form_page(request, form, f"Void receipt {p.receipt_no}", reverse("crm:enrollment_detail", args=[p.enrollment_id]),
                     extra={"note": "Receipts are never deleted. Voiding keeps a record and returns the amount to the balance."},
                     submit="Void receipt")


@perm_required("reminders")
@require_POST
def enrollment_remind(request, pk):
    e = get_object_or_404(Enrollment.objects.select_related("student", "course"), pk=pk)
    entry = whatsapp.send_fee_reminder(e, user=request.user)
    level = messages.SUCCESS if entry.status in ("SENT", "SIMULATED") else messages.WARNING
    text = f"Reminder: {entry.get_status_display().lower()}."
    if entry.error:
        text += f" {entry.error}"
    messages.add_message(request, level, text)
    return redirect("crm:enrollment_detail", pk=pk)


# ------------------------------------------------------------ pending fees
@perm_required("fees.view")
def pending_fees(request):
    q = request.GET.get("q", "").strip()
    rows = services.pending_enrollments(q, only_overdue=request.GET.get("overdue") == "1")
    page, qstr = paginate(request, rows, 30)
    return render(request, "crm/pending_fees.html", {
        "page": page, "qstr": qstr, "q": q, "overdue_only": request.GET.get("overdue") == "1",
        "total": sum((e.balance_db for e in rows), ZERO), "whatsapp_ready": whatsapp.is_configured()})


@perm_required("reminders")
@require_POST
def run_reminders(request):
    results = whatsapp.run_automatic_reminders(user=request.user)
    if results:
        messages.success(request, f"{len(results)} reminder(s) processed: " + ", ".join(
            sorted({r[3].lower() for r in results})) + ". See Messages for details.")
    else:
        messages.info(request, "No reminders are due right now.")
    return redirect("crm:pending_fees")


@perm_required("fees.view")
def message_list(request):
    qs = MessageLog.objects.select_related("student", "lead", "enrollment__course", "sender")
    if request.GET.get("status"):
        qs = qs.filter(status=request.GET["status"])
    page, qstr = paginate(request, qs, 40)
    return render(request, "crm/message_list.html", {"page": page, "qstr": qstr, "statuses": MessageLog.Status.choices,
                                                      "f": request.GET})


# ----------------------------------------------------------------- finance
def _range(request):
    today = date.today()
    try:
        start = date.fromisoformat(request.GET.get("from", ""))
    except ValueError:
        start = today.replace(day=1)
    try:
        end = date.fromisoformat(request.GET.get("to", ""))
    except ValueError:
        end = today
    return start, end


@perm_required("finance.view")
def finance(request):
    start, end = _range(request)
    today = date.today()
    pays = Payment.objects.filter(is_void=False, date__range=(start, end))
    exps = Expense.objects.filter(date__range=(start, end))
    income = pays.aggregate(s=Coalesce(Sum("amount"), Value(ZERO)))["s"]
    spent = exps.aggregate(s=Coalesce(Sum("amount"), Value(ZERO)))["s"]
    by_cat = [{"label": Expense.Category(r["category"]).label, "total": r["t"]}
              for r in exps.values("category").annotate(t=Sum("amount")).order_by("-t")]
    by_method = [{"label": Payment.Method(r["method"]).label, "total": r["t"]}
                 for r in pays.values("method").annotate(t=Sum("amount")).order_by("-t")]
    by_course = list(pays.values(name=F("enrollment__course__name")).annotate(t=Sum("amount")).order_by("-t"))
    first = (today.replace(day=1) - timedelta(days=330)).replace(day=1)
    inc_m = {r["m"].date() if hasattr(r["m"], "date") else r["m"]: r["t"] for r in
             Payment.objects.filter(is_void=False, date__gte=first).annotate(m=TruncMonth("date")).values("m").annotate(t=Sum("amount"))}
    exp_m = {r["m"].date() if hasattr(r["m"], "date") else r["m"]: r["t"] for r in
             Expense.objects.filter(date__gte=first).annotate(m=TruncMonth("date")).values("m").annotate(t=Sum("amount"))}
    months, m = [], first
    while m <= today:
        i, x = inc_m.get(m, ZERO), exp_m.get(m, ZERO)
        months.append({"month": m, "income": i, "expense": x, "net": i - x})
        m = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
    fy_year = today.year if (today.month, today.day) >= (7, 16) else today.year - 1
    page, qstr = paginate(request, exps, 15)
    return render(request, "crm/finance.html", {
        "start": start, "end": end, "income": income, "spent": spent, "net": income - spent,
        "by_cat": by_cat, "by_method": by_method, "by_course": by_course, "months": months[::-1][:12],
        "page": page, "qstr": qstr, "today": today, "month_start": today.replace(day=1),
        "fy_start": date(fy_year, 7, 16), "can_edit": request.user.has_crm_perm("finance.edit")})


@perm_required("finance.edit")
def expense_new(request):
    form = ExpenseForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        x = form.save(commit=False)
        x.created_by = request.user
        x.save()
        messages.success(request, "Expense recorded.")
        return redirect("crm:finance")
    return form_page(request, form, "Record expense", reverse("crm:finance"))


@perm_required("finance.edit")
def expense_edit(request, pk):
    x = get_object_or_404(Expense, pk=pk)
    form = ExpenseForm(request.POST or None, instance=x)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Expense updated.")
        return redirect("crm:finance")
    return form_page(request, form, "Edit expense", reverse("crm:finance"))


@perm_required("finance.view")
def export_payments(request):
    start, end = _range(request)
    log_action("EXPORT", detail=f"Payments CSV {start} to {end}")
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="payments_{start}_{end}.csv"'
    w = csv.writer(resp)
    w.writerow(["Receipt", "Date", "Student", "Course", "Amount", "Method", "Reference", "Void"])
    for p in Payment.objects.filter(date__range=(start, end)).select_related("enrollment__student", "enrollment__course").order_by("date", "id"):
        w.writerow([p.receipt_no, p.date, csv_safe(p.enrollment.student.full_name), csv_safe(p.enrollment.course.name),
                    p.amount, p.get_method_display(), csv_safe(p.reference), "yes" if p.is_void else ""])
    return resp


@perm_required("finance.view")
def export_pending(request):
    log_action("EXPORT", detail="Pending fees CSV")
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="pending_fees_{date.today()}.csv"'
    w = csv.writer(resp)
    w.writerow(["Student", "Phone", "Course", "Net fee", "Paid", "Balance", "Due date", "Overdue now"])
    for e in services.pending_enrollments():
        w.writerow([csv_safe(e.student.full_name), e.student.phone_display, csv_safe(e.course.name),
                    e.net_fee_db, e.paid_db, e.balance_db, e.due.due_date or "", e.due.due_now])
    return resp


@perm_required("finance.view")
def export_expenses(request):
    start, end = _range(request)
    log_action("EXPORT", detail=f"Expenses CSV {start} to {end}")
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="expenses_{start}_{end}.csv"'
    w = csv.writer(resp)
    w.writerow(["Date", "Category", "Amount", "Description", "Paid to", "Reference"])
    for x in Expense.objects.filter(date__range=(start, end)).order_by("date", "id"):
        w.writerow([x.date, x.get_category_display(), x.amount, csv_safe(x.description), csv_safe(x.paid_to), csv_safe(x.reference)])
    return resp


# ------------------------------------------------------------------- audit
@perm_required("audit.view")
def audit_list(request):
    qs = AuditLog.objects.all()
    if request.GET.get("action"):
        qs = qs.filter(action=request.GET["action"])
    if request.GET.get("user"):
        qs = qs.filter(username__icontains=request.GET["user"])
    if request.GET.get("q"):
        qs = qs.filter(Q(object_repr__icontains=request.GET["q"]) | Q(detail__icontains=request.GET["q"]))
    page, qstr = paginate(request, qs, 50)
    actions = AuditLog.objects.order_by().values_list("action", flat=True).distinct()
    return render(request, "crm/audit_list.html", {"page": page, "qstr": qstr, "actions": sorted(actions), "f": request.GET})


# ------------------------------------------------------------------- voice
@perm_required("voice")
def voice_page(request):
    return render(request, "crm/voice.html", {
        "engine": settings.VOICE_LLM_PROVIDER if (
            (settings.VOICE_LLM_PROVIDER == "gemini" and settings.GEMINI_API_KEY) or
            (settings.VOICE_LLM_PROVIDER == "anthropic" and settings.ANTHROPIC_API_KEY)) else "rules",
        "recent": VoiceCommand.objects.filter(user=request.user)[:8]})


def _json_body(request):
    try:
        return json.loads(request.body or b"{}")
    except ValueError:
        return None


@perm_required("voice")
@require_POST
def voice_parse(request):
    body = _json_body(request)
    transcript = ((body or {}).get("transcript") or "").strip()[:500]
    if not transcript:
        return JsonResponse({"error": "Nothing to process. Speak or type a command."}, status=400)
    parsed, engine = voice.parse(transcript)
    plan = voice.resolve(parsed.get("action", "unknown"), parsed.get("params", {}), request.user)
    cmd = VoiceCommand.objects.create(user=request.user, transcript=transcript, parsed=json.dumps(parsed), action=plan.action)
    log_action("VOICE", detail=f"Voice command parsed as {plan.action} ({engine})")
    out = {"id": str(cmd.id), "engine": engine, "preview": plan.preview(), "transcript": transcript}
    if plan.action == "lookup_dues" and not plan.errors:  # read-only: no confirmation needed
        msg, url_name, arg = voice.execute(plan, request.user)
        cmd.status, cmd.result = VoiceCommand.Status.DONE, msg[:300]
        cmd.save()
        out.update(executed=True, message=msg, url=reverse(url_name, args=[arg]))
    return JsonResponse(out)


@perm_required("voice")
@require_POST
def voice_confirm(request):
    body = _json_body(request) or {}
    cmd = VoiceCommand.objects.filter(pk=body.get("id"), user=request.user, status=VoiceCommand.Status.PREVIEW).first() \
        if body.get("id") else None
    if not cmd:
        return JsonResponse({"error": "This command is no longer available. Please say it again."}, status=404)
    if cmd.created_at < timezone.now() - timedelta(minutes=settings.VOICE_PREVIEW_TTL_MINUTES):
        return JsonResponse({"error": "This command expired. Please say it again."}, status=410)
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    plan = voice.resolve(cmd.action, params, request.user)
    if plan.errors or not plan.ok:
        return JsonResponse({"ok": False, "preview": plan.preview()}, status=400)
    try:
        with transaction.atomic():
            msg, url_name, arg = voice.execute(plan, request.user)
    except ValidationError as exc:
        plan.errors.append(exc.messages[0])
        cmd.status, cmd.result = VoiceCommand.Status.FAILED, exc.messages[0][:300]
        cmd.save()
        return JsonResponse({"ok": False, "preview": plan.preview()}, status=400)
    cmd.status, cmd.result = VoiceCommand.Status.DONE, msg[:300]
    cmd.save()
    log_action("VOICE", detail=f"Voice command executed: {cmd.action}")
    return JsonResponse({"ok": True, "message": msg, "url": reverse(url_name, args=[arg])})


# ----------------------------------------------------- external integrations
@csrf_exempt
@require_POST
def api_lead(request):
    """POST a lead from the website form, Make.com, n8n, Meta lead ads ...
    Header: X-API-Key: <LEAD_API_KEY>   Body: JSON or form fields name, phone, email, course, source, message"""
    if not settings.LEAD_API_KEY:
        return JsonResponse({"error": "Lead API is disabled"}, status=503)
    supplied = request.headers.get("X-API-Key", "")
    if not hmac.compare_digest(supplied.encode(), settings.LEAD_API_KEY.encode()):
        return JsonResponse({"error": "Unauthorized"}, status=401)
    if len(request.body) > 20_000:
        return JsonResponse({"error": "Payload too large"}, status=413)
    data = _json_body(request) if "json" in (request.content_type or "") else request.POST.dict()
    if not isinstance(data, dict):
        return JsonResponse({"error": "Invalid body"}, status=400)
    name, phone = str(data.get("name", "")).strip()[:150], str(data.get("phone", "")).strip()[:30]
    from config.crypto import normalize_phone
    if not name or not (10 <= len(normalize_phone(phone)) <= 15):
        return JsonResponse({"error": "name and a valid phone are required"}, status=400)
    course = services.resolve_course(str(data.get("course", ""))) if data.get("course") else None
    lead, created = services.create_lead(
        name, phone, None, course=course, source=voice._source(str(data.get("source", "website")) or "website") if data.get("source") else Lead.Source.WEBSITE,
        email=str(data.get("email", ""))[:254], notes=str(data.get("message", ""))[:1000])
    log_action("CREATE" if created else "UPDATE", lead, detail="Lead received via API", request=request)
    return JsonResponse({"ok": True, "created": created, "id": lead.pk}, status=201 if created else 200)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def whatsapp_webhook(request):
    if request.method == "GET":
        if (settings.WHATSAPP_VERIFY_TOKEN and request.GET.get("hub.mode") == "subscribe"
                and hmac.compare_digest(request.GET.get("hub.verify_token", ""), settings.WHATSAPP_VERIFY_TOKEN)):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponse(status=403)
    secret = settings.WHATSAPP_APP_SECRET
    if secret:
        expected = "sha256=" + hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, request.headers.get("X-Hub-Signature-256", "")):
            return HttpResponse(status=403)
    elif not settings.DEBUG:
        return HttpResponse(status=403)  # never accept unsigned webhooks in production
    payload = _json_body(request)
    if not isinstance(payload, dict):
        return HttpResponseBadRequest()
    whatsapp.handle_webhook(payload)
    return HttpResponse("ok")


# -------------------------------------------------------------------- PDF bills
def _slug(text):
    return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")[:40] or "bill"


def _pdf_response(request, pdf, filename):
    resp = HttpResponse(pdf, content_type="application/pdf")
    mode = "attachment" if request.GET.get("download") else "inline"
    resp["Content-Disposition"] = f'{mode}; filename="{filename}"'
    return resp


@perm_required("fees.view")
def enrollment_bill(request, pk):
    """PDF bill for one course: total fee, paid, balance due for clearance."""
    from . import billing
    e = get_object_or_404(Enrollment.objects.with_balance().select_related("student", "course", "batch")
                          .prefetch_related("installments"), pk=pk)
    pdf = billing.build_bill(e.student, [e], f"BILL-{e.pk:05d}-{date.today():%Y%m%d}")
    log_action("EXPORT", e, detail="Fee bill PDF")
    return _pdf_response(request, pdf, f"bill_{_slug(e.student.full_name)}_{_slug(e.course.name)}_{date.today():%Y%m%d}.pdf")


@perm_required("fees.view")
def student_bill(request, pk):
    """One PDF statement covering all of a student's current courses."""
    from . import billing
    student = get_object_or_404(Student, pk=pk)
    enrs = list(Enrollment.objects.with_balance().filter(student=student).exclude(status="DROPPED")
                .select_related("student", "course", "batch").prefetch_related("installments")
                .order_by("enrolled_on", "id"))
    if not enrs:
        messages.info(request, "This student has no current enrolments to bill.")
        return redirect("crm:student_detail", pk=pk)
    pdf = billing.build_bill(student, enrs, f"STMT-{student.pk:05d}-{date.today():%Y%m%d}")
    log_action("EXPORT", student, detail="Fee statement PDF")
    return _pdf_response(request, pdf, f"statement_{_slug(student.full_name)}_{date.today():%Y%m%d}.pdf")
