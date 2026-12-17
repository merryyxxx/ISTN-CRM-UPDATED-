"""The leads spreadsheet: tabs per course, inline editing, paste-in, bulk actions."""
import csv
import io
import json
from datetime import date

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_POST

from config.crypto import normalize_phone, phone_index

from . import messaging, services
from .forms import SheetForm
from .models import Course, Lead, LeadSheet, MessageTemplate
from .views import form_page, perm_required

User = get_user_model()
PAGE = 300
SORTS = {"name": "name", "-name": "-name", "course": "course_interest__name", "status": "status",
         "followup": "next_followup", "created": "created_at", "-created": "-created_at",
         "contacted": "last_contacted", "-contacted": "-last_contacted", "phone": "created_at"}


def _json(request):
    try:
        return json.loads(request.body or b"{}")
    except ValueError:
        return None


def _scope(ref):
    """(sheet or None, queryset, label) for a tab reference."""
    if ref == "all":
        return None, Lead.objects.all(), "All leads"
    if ref == "unsorted":
        return None, Lead.objects.filter(sheet__isnull=True), "Unsorted"
    sheet = get_object_or_404(LeadSheet, pk=ref)
    return sheet, Lead.objects.filter(sheet=sheet), sheet.name


def _row_ctx(request, lead=None):
    return {"lead": lead, "courses": Course.objects.filter(is_active=True), "users": User.objects.filter(is_active=True),
            "sources": Lead.Source.choices, "statuses": Lead.Status.choices, "request": request,
            "can_edit": True, "can_msg": request.user.has_crm_perm("messages"), "today": date.today()}


def _row_html(request, lead):
    ctx = _row_ctx(request, lead)
    ctx["sheet"] = lead.sheet
    return render_to_string("crm/_sheet_row.html", ctx, request)


@perm_required("leads.view")
def sheet_index(request):
    first = LeadSheet.objects.first()
    if first is None:
        first = LeadSheet.objects.create(name="General")
    return redirect("crm:sheet_view", ref=first.pk)


@perm_required("leads.view")
def sheet_view(request, ref):
    sheet, qs, label = _scope(ref)
    qs = qs.select_related("course_interest", "assigned_to")
    q = request.GET.get("q", "").strip()
    if q:
        digits = "".join(ch for ch in q if ch.isdigit())
        qs = qs.filter(Q(name__icontains=q) | Q(phone_idx=phone_index(q) if len(digits) >= 9 else "-"))
    if request.GET.get("status"):
        qs = qs.filter(status=request.GET["status"])
    if request.GET.get("due") == "1":
        qs = qs.exclude(status__in=["ENROLLED", "LOST"]).filter(next_followup__lte=date.today())
    sort = request.GET.get("sort", "created")
    qs = qs.order_by(SORTS.get(sort, "created_at"), "id")
    page = Paginator(qs, PAGE).get_page(request.GET.get("page"))
    qd = request.GET.copy()
    qd.pop("page", None)
    ctx = _row_ctx(request)
    ctx.update(
        sheet=sheet, ref=str(ref), label=label, page=page, qstr=qd.urlencode(), f=request.GET, sort=sort,
        sheets=LeadSheet.objects.annotate(n=Count("leads")), all_count=Lead.objects.count(),
        unsorted_count=Lead.objects.filter(sheet__isnull=True).count(),
        wa_templates=MessageTemplate.objects.filter(is_active=True).exclude(kind="FEE"),
        senders=messaging.active_senders(), current_sender=messaging.pick_sender(request),
        can_edit=request.user.has_crm_perm("leads.edit"), can_msg=request.user.has_crm_perm("messages"),
        today=date.today())
    return render(request, "crm/sheet.html", ctx)


# ----------------------------------------------------------- tab management
@perm_required("leads.edit")
def sheet_new(request):
    form = SheetForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        sheet = form.save(commit=False)
        sheet.position = (LeadSheet.objects.count() + 1) * 10
        sheet.save()
        messages.success(request, f"Sheet “{sheet.name}” created.")
        return redirect("crm:sheet_view", ref=sheet.pk)
    return form_page(request, form, "New sheet", reverse("crm:sheet_index"),
                     extra={"note": "Make one sheet per course (or campaign). Pick the course so new rows fill it in automatically."},
                     submit="Create sheet")


@perm_required("leads.edit")
def sheet_rename(request, pk):
    sheet = get_object_or_404(LeadSheet, pk=pk)
    form = SheetForm(request.POST or None, instance=sheet)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("crm:sheet_view", ref=sheet.pk)
    return form_page(request, form, f"Edit sheet – {sheet.name}", reverse("crm:sheet_view", args=[pk]),
                     extra={"delete_url": reverse("crm:sheet_delete", args=[pk])})


@perm_required("leads.edit")
@require_POST
def sheet_delete(request, pk):
    sheet = get_object_or_404(LeadSheet, pk=pk)
    n = sheet.leads.count()
    sheet.delete()  # leads are kept: they move to the Unsorted tab
    messages.success(request, f"Sheet deleted. Its {n} lead(s) were moved to Unsorted." if n else "Sheet deleted.")
    return redirect("crm:sheet_index")


# --------------------------------------------------------------- cell edits
def apply_field(lead, field, value):
    """Set one grid field from a string. Returns an error text or None."""
    value = (value or "").strip()
    if field == "name":
        lead.name = value[:150]
    elif field == "phone":
        if value:
            norm = normalize_phone(value)
            if not 10 <= len(norm) <= 15:
                return "That does not look like a valid phone number."
            lead.phone = norm
        else:
            lead.phone = ""
    elif field == "course_interest":
        if value:
            course = Course.objects.filter(pk=value).first() if value.isdigit() else None
            if not course:
                return "Unknown course."
            lead.course_interest = course
        else:
            lead.course_interest = None
    elif field == "source":
        if value not in dict(Lead.Source.choices):
            return "Unknown source."
        lead.source = value
    elif field == "status":
        if value not in dict(Lead.Status.choices):
            return "Unknown status."
        lead.status = value
    elif field == "next_followup":
        try:
            lead.next_followup = date.fromisoformat(value) if value else None
        except ValueError:
            return "Use the date picker."
    elif field == "notes":
        lead.notes = value[:2000]
    elif field == "assigned_to":
        if value:
            user = User.objects.filter(pk=value, is_active=True).first() if value.isdigit() else None
            if not user:
                return "Unknown user."
            lead.assigned_to = user
        else:
            lead.assigned_to = None
    else:
        return "This column cannot be edited."
    return None


@perm_required("leads.edit")
@require_POST
def sheet_cell(request):
    body = _json(request) or {}
    lead = Lead.objects.filter(pk=body.get("id")).first() if str(body.get("id", "")).isdigit() else None
    if not lead:
        return JsonResponse({"error": "This row no longer exists. Reload the page."}, status=404)
    field = body.get("field")
    err = apply_field(lead, field, str(body.get("value", "")))
    if err:
        return JsonResponse({"error": err}, status=400)
    lead.save()
    out = {"ok": True, "value": lead.phone if field == "phone" else None}
    if field == "phone" and lead.phone:
        if Lead.objects.filter(phone_idx=lead.phone_idx).exclude(pk=lead.pk).exclude(status="LOST").exists():
            out["warning"] = "Another lead has this phone number."
    return JsonResponse(out)


def _new_lead(request, sheet, data):
    """Create a lead from a dict of strings; returns (lead|None, error)."""
    lead = Lead(sheet=sheet, created_by=request.user, assigned_to=request.user,
                course_interest=sheet.course if sheet else None, source=Lead.Source.OTHER)
    for field in ("name", "phone", "course_interest", "source", "status", "next_followup", "notes"):
        if data.get(field) not in (None, ""):
            err = apply_field(lead, field, str(data[field]))
            if err:
                return None, err
    if not lead.name and not lead.phone:
        return None, "Type a name or a phone number first."
    lead.save()
    return lead, None


@perm_required("leads.edit")
@require_POST
def sheet_row(request, ref):
    sheet, _, _ = _scope(ref)
    body = _json(request) or {}
    lead, err = _new_lead(request, sheet, body.get("fields") or {})
    if err:
        return JsonResponse({"error": err}, status=400)
    return JsonResponse({"ok": True, "id": lead.pk, "html": _row_html(request, lead)})


# -------------------------------------------------------------- paste rows
HEADER_KEYS = [("name", ("name",)), ("phone", ("phone", "contact", "mobile", "number", "whatsapp")),
               ("course_interest", ("course", "interest")), ("source", ("source", "from")),
               ("status", ("status",)), ("notes", ("note", "remark", "comment")),
               ("next_followup", ("follow",))]
DEFAULT_ORDER = ["name", "phone", "course_interest", "source", "notes"]


def parse_paste(text):
    delim = "\t" if "\t" in text else ","
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim)]
    rows = [r for r in rows if any(r)]
    if not rows:
        return []
    first = [c.lower() for c in rows[0]]
    mapping = None
    if "name" in first and any(any(k in c for k in ("phone", "contact", "mobile", "number")) for c in first):
        mapping = []
        for c in first:
            mapping.append(next((f for f, keys in HEADER_KEYS if any(k in c for k in keys)), None))
        rows = rows[1:]
    mapping = mapping or DEFAULT_ORDER
    return [{f: r[i] for i, f in enumerate(mapping) if f and i < len(r)} for r in rows]


@perm_required("leads.edit")
@require_POST
def sheet_paste(request, ref):
    from .voice import _source
    sheet, _, _ = _scope(ref)
    body = _json(request) or {}
    rows = parse_paste(str(body.get("text", ""))[:200_000])
    if not rows:
        return JsonResponse({"error": "Nothing to paste."}, status=400)
    if len(rows) > 500:
        return JsonResponse({"error": "Paste at most 500 rows at a time."}, status=400)
    created, skipped = 0, []
    for i, d in enumerate(rows, start=1):
        name, raw_phone = d.get("name", "").strip(), d.get("phone", "").strip()
        digits = normalize_phone(raw_phone)
        valid = 10 <= len(digits) <= 15
        notes = d.get("notes", "")
        if raw_phone and not valid:
            notes = (notes + f" Original phone: {raw_phone}").strip()
        if not name and not valid:
            skipped.append(f"Row {i}: no name or valid phone")
            continue
        if valid and Lead.objects.filter(phone_idx=phone_index(digits)).exclude(status="LOST").exists():
            skipped.append(f"Row {i}: {name or digits} already exists")
            continue
        course = services.resolve_course(d.get("course_interest", "")) if d.get("course_interest") else None
        lead = Lead(sheet=sheet, name=name[:150], phone=digits if valid else "", notes=notes[:2000],
                    course_interest=course or (sheet.course if sheet else None),
                    source=_source(d["source"]) if d.get("source") else Lead.Source.OTHER,
                    created_by=request.user, assigned_to=request.user)
        if d.get("status", "").upper().replace(" ", "_").replace("-", "_") in dict(Lead.Status.choices):
            lead.status = d["status"].upper().replace(" ", "_").replace("-", "_")
        if d.get("next_followup"):
            apply_field(lead, "next_followup", d["next_followup"])
        lead.save()
        created += 1
    return JsonResponse({"ok": True, "created": created, "skipped": skipped[:20], "skipped_count": len(skipped)})


# ------------------------------------------------------------ bulk actions
@perm_required("leads.edit")
@require_POST
def sheet_bulk(request):
    body = _json(request) or {}
    ids = [int(x) for x in body.get("ids", []) if str(x).isdigit()][:1000]
    action, value = body.get("action"), str(body.get("value", ""))
    leads = list(Lead.objects.filter(pk__in=ids))
    if not leads:
        return JsonResponse({"error": "Select some rows first."}, status=400)
    if action == "move":
        if value == "unsorted":
            target = None
        else:
            target = LeadSheet.objects.filter(pk=value).first() if value.isdigit() else None
            if not target:
                return JsonResponse({"error": "Unknown sheet."}, status=400)
        for l in leads:
            l.sheet = target
            l.save()
    elif action == "status":
        if value not in dict(Lead.Status.choices):
            return JsonResponse({"error": "Unknown status."}, status=400)
        for l in leads:
            l.status = value
            l.save()
    else:
        return JsonResponse({"error": "Unknown action."}, status=400)
    return JsonResponse({"ok": True, "count": len(leads)})
