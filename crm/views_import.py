"""Owner-only spreadsheet import with preview, reconciliation and undo."""
import json
from datetime import date

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import importer
from .forms import ImportForm
from .models import ImportRun
from .views import perm_required

MAX_BYTES = 5 * 1024 * 1024


def _report(run):
    try:
        return json.loads(run.report) if run.report else {}
    except ValueError:
        return {}


@perm_required("import")
def import_index(request):
    form = ImportForm(request.POST or None, request.FILES or None,
                      initial={"first_block_date": date(2026, 5, 1)})
    if request.method == "POST" and form.is_valid():
        f = form.cleaned_data["file"]
        if f.size > MAX_BYTES:
            form.add_error("file", "File is larger than 5 MB.")
        else:
            data = f.read()
            digest = importer.sha(data)
            if ImportRun.objects.filter(sha256=digest, status="DONE").exists() and not form.cleaned_data["again"]:
                form.add_error("again", "This exact file was already imported. Tick this box only if you really want it twice.")
            else:
                try:
                    result = importer.parse_upload(f.name, data, form.cleaned_data["first_block_date"])
                except Exception:
                    form.add_error("file", "Could not read this file. Export the sheet as CSV or TSV (or upload the .xlsx) and try again.")
                else:
                    raw = "" if f.name.lower().endswith((".xlsx", ".xlsm")) else data.decode("utf-8-sig", errors="replace")
                    run = ImportRun.objects.create(
                        user=request.user, filename=f.name[:200], sha256=digest,
                        first_block_date=form.cleaned_data["first_block_date"], raw=raw,
                        report=json.dumps({"blocks": importer.summarise(result),
                                           "warnings": [[r, t] for r, t in result.warnings]}))
                    if not raw:   # xlsx: keep parsed rows by re-serialising to TSV text
                        rows = importer.rows_from_xlsx(data)
                        run.raw = "\n".join("\t".join(r) for r in rows)
                        run.save(update_fields=["raw"])
                    return redirect("crm:import_preview", pk=run.pk)
    return render(request, "crm/import.html", {
        "form": form, "runs": ImportRun.objects.all()[:10]})


@perm_required("import")
def import_preview(request, pk):
    run = get_object_or_404(ImportRun, pk=pk)
    rep = _report(run)
    blocks = rep.get("blocks", [])
    from decimal import Decimal
    for b in blocks:
        for mine, theirs, key in (("fee", "sheet_fee", "fee_diff"), ("paid", "sheet_paid", "paid_diff"),
                                  ("expense", "sheet_expense", "exp_diff")):
            if b.get(theirs) not in (None, "None"):
                d = Decimal(b[mine]) - Decimal(b[theirs])
                b[key] = f"{d:+,.0f}" if abs(d) >= 1 else ""
            else:
                b[theirs] = None
    return render(request, "crm/import_preview.html", {
        "run": run, "blocks": blocks, "warnings": rep.get("warnings", []),
        "counts": rep.get("counts"), "student_total": sum(b["students"] for b in blocks),
        "expense_total": sum(b["expenses"] for b in blocks)})


@perm_required("import")
@require_POST
def import_run(request, pk):
    run = get_object_or_404(ImportRun, pk=pk)
    if run.status != ImportRun.Status.PREVIEW or not run.raw:
        messages.error(request, "This import was already run or has expired. Upload the file again.")
        return redirect("crm:import_index")
    result = importer.parse_rows(importer.read_rows(run.raw), run.first_block_date or date(2026, 5, 1))
    counts = importer.run_import(result, request.user, run)
    rep = _report(run)
    rep["counts"] = counts
    run.report = json.dumps(rep)
    run.raw = ""            # do not keep the uploaded file around
    run.status = ImportRun.Status.DONE
    run.save()
    messages.success(request, "Import finished. Check Students, Pending fees and Finance.")
    return redirect("crm:import_preview", pk=run.pk)


@perm_required("import")
@require_POST
def import_undo(request, pk):
    run = get_object_or_404(ImportRun, pk=pk, status=ImportRun.Status.DONE)
    try:
        importer.rollback(run)
        messages.success(request, "Import undone. The imported students, payments and expenses were removed.")
    except ValidationError as e:
        messages.error(request, e.messages[0])
    return redirect("crm:import_preview", pk=pk)


@perm_required("import")
@require_POST
def import_discard(request, pk):
    run = get_object_or_404(ImportRun, pk=pk, status=ImportRun.Status.PREVIEW)
    run.delete()
    return redirect("crm:import_index")
