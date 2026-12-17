from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from accounts.permissions import has_perm

from . import messaging, services
from .audit import log_action
from .certificate import build_certificate
from .models import Attendance, Certificate, Course, Enrollment, Lead, MessageLog
from .views import perm_required

SOON_DAYS = 3


def _date(text, default):
    try:
        return parse_date(text or "") or default
    except ValueError:
        return default


@perm_required("reminders")
def fees_today(request):
    today = date.today()
    rows = [e for e in services.pending_enrollments(today=today)
            if e.due.due_now > 0 or (e.due.days_overdue is not None and -SOON_DAYS <= e.due.days_overdue <= 0)]
    done = set(MessageLog.objects.filter(
        enrollment__in=rows, created_at__date=today,
        status__in=[MessageLog.Status.OPENED, MessageLog.Status.SENT]).values_list("enrollment_id", flat=True))
    for e in rows:
        e.done = e.pk in done
        e.amount_now = e.due.due_now or e.due.outstanding
    rows.sort(key=lambda e: (e.done, -(e.due.days_overdue or 0)))
    sender = messaging.pick_sender(request, request.GET.get("n"))
    return render(request, "crm/fees_today.html", {
        "rows": rows, "left": sum(not e.done for e in rows), "today": today,
        "senders": messaging.active_senders(), "current": sender.pk if sender else None})


@perm_required("students.view")
def attendance(request):
    day = min(_date(request.POST.get("date") or request.GET.get("date"), date.today()), date.today())
    cid = request.POST.get("course") or request.GET.get("course") or ""
    bid = request.POST.get("batch") or request.GET.get("batch") or ""
    course = Course.objects.filter(pk=cid).first() if cid.isdigit() else None
    rows = []
    if course:
        qs = Enrollment.objects.filter(course=course, status="ACTIVE", enrolled_on__lte=day)
        if bid.isdigit():
            qs = qs.filter(batch_id=bid)
        rows = list(qs.select_related("student", "batch").annotate(
            total=Count("attendance"), there=Count("attendance", filter=Q(attendance__present=True))
        ).order_by("student__full_name"))
    if request.method == "POST" and course:
        if not has_perm(request.user, "students.edit"):
            raise PermissionDenied
        present = set(request.POST.getlist("present"))
        shown = set(request.POST.getlist("shown"))
        with transaction.atomic():
            for e in rows:
                if str(e.pk) in shown:
                    Attendance.objects.update_or_create(enrollment=e, date=day,
                                                        defaults={"present": str(e.pk) in present})
        log_action("UPDATE", course, detail=f"Attendance {day}")
        messages.success(request, f"Attendance saved for {day:%d %b %Y}.")
        return redirect(f"{request.path}?course={course.pk}&batch={bid}&date={day.isoformat()}")
    marks = dict(Attendance.objects.filter(enrollment__in=rows, date=day).values_list("enrollment_id", "present"))
    for e in rows:
        e.mark = marks.get(e.pk, False)
        e.percent = round(100 * e.there / e.total) if e.total else None
    return render(request, "crm/attendance.html", {
        "courses": Course.objects.all(), "course": course, "bid": bid, "day": day, "rows": rows,
        "batches": course.batches.all() if course else []})


@perm_required("students.view")
def certificate_list(request):
    qs = Enrollment.objects.filter(status__in=["ACTIVE", "COMPLETED"]).select_related(
        "student", "course", "certificate").order_by("status", "student__full_name")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(student__full_name__icontains=q) | Q(course__name__icontains=q))
    rows = list(qs.with_balance()[:200])
    return render(request, "crm/certificates.html", {"rows": rows, "q": q})


@perm_required("students.edit")
@require_POST
def certificate_issue(request, pk):
    with transaction.atomic():
        e = get_object_or_404(Enrollment.objects.select_for_update(), pk=pk)
        if e.status == "DROPPED":
            messages.error(request, "A dropped enrolment cannot get a certificate.")
            return redirect("crm:certificate_list")
        cert = Certificate.objects.filter(enrollment=e).first()
        if not cert:
            e.status = "COMPLETED"
            e.save()
            cert = Certificate.objects.create(enrollment=e, number=f"ISTN-C-{date.today().year}-{e.pk:05d}")
            log_action("CREATE", cert)
    messages.success(request, f"Certificate {cert.number} is ready to download.")
    return redirect("crm:certificate_list")


@perm_required("students.view")
def certificate_pdf(request, pk):
    cert = get_object_or_404(Certificate.objects.select_related("enrollment__student", "enrollment__course"), pk=pk)
    log_action("VIEW", cert)
    res = HttpResponse(build_certificate(cert), content_type="application/pdf")
    res["Content-Disposition"] = f'attachment; filename="{cert.number}.pdf"'
    return res


@perm_required("leads.view")
def conversion(request):
    start = _date(request.GET.get("from"), date.today() - timedelta(days=90))
    end = _date(request.GET.get("to"), date.today())
    leads = Lead.objects.filter(created_at__date__range=(start, end))
    won = Q(status=Lead.Status.ENROLLED) | Q(student__isnull=False)

    def table(field, label):
        out = []
        for r in leads.values(field).annotate(n=Count("id"), won=Count("id", filter=won)).order_by("-n"):
            out.append({"name": label(r[field]), "n": r["n"], "won": r["won"], "rate": round(100 * r["won"] / r["n"])})
        return out

    sources = dict(Lead.Source.choices)
    names = dict(Course.objects.values_list("id", "name"))
    total, total_won = leads.count(), leads.filter(won).count()
    return render(request, "crm/conversion.html", {
        "start": start, "end": end, "total": total, "won": total_won,
        "rate": round(100 * total_won / total) if total else 0,
        "tables": [("By lead source", table("source", lambda v: sources.get(v, v))),
                   ("By course", table("course_interest", lambda v: names.get(v, "Not chosen")))]})
