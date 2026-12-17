"""Import the institute's monthly enrolment / fee / expense spreadsheets.

Each monthly block looks like:
    <MONTH YEAR ENROLLMENT> / header row / one row per student / totals row
A student row may ALSO carry an expense (EXPENDITURE + REMARKS columns), and rows with only
an expense are allowed. The importer
  * parses everything first (no database writes) and produces a preview with warnings and a
    reconciliation against the totals written in your sheet,
  * then imports in one transaction, tagged with an ImportRun so it can be undone.
"""
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction

from config.crypto import normalize_phone, phone_index

from . import catalog
from .audit import log_action
from .middleware import audit_suppressed
from .models import Batch, Course, Enrollment, Expense, ImportRun, Payment, Student

ZERO = Decimal("0")
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
SECTION_RE = re.compile(r"^\s*(?P<month>jan\w*|feb\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*)\s+(?P<year>20\d\d)\b", re.I)
FIRST_BLOCK_RE = re.compile(r"^\s*new\s+enrol\w*\s+(?P<year>20\d\d)", re.I)
SCHEDULE_RE = re.compile(r"(\d\s*(am|pm|:)|\bam\b|\bpm\b|online|\bphy|physical|recorded)", re.I)
DROP_RE = re.compile(r"left due|changed (her|his|their) mind|\bdropped\b", re.I)


def money(v):
    """'' -> None, '-' -> 0, '12,999' -> Decimal; unparsable -> None."""
    s = str(v if v is not None else "").strip().replace(",", "").replace("Rs.", "").replace("Rs", "").strip()
    if s == "":
        return None
    if s in ("-", "–"):
        return ZERO
    try:
        return Decimal(s).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


@dataclass
class StudentRow:
    row: int
    name: str
    phone: str
    phone_raw: str
    course: str
    course_raw: str
    schedule: str
    note: str
    total: Decimal
    paid: Decimal
    discount: Decimal
    dropped: bool
    flags: list = field(default_factory=list)


@dataclass
class ExpenseRow:
    row: int
    amount: Decimal
    remark: str
    category: str


@dataclass
class Block:
    label: str
    day: date
    students: list = field(default_factory=list)
    expenses: list = field(default_factory=list)
    control: dict = field(default_factory=dict)   # totals written in the sheet itself


@dataclass
class ParseResult:
    blocks: list
    warnings: list      # (row, text)


def read_rows(raw_text):
    sample = raw_text[:3000]
    delim = "\t" if sample.count("\t") >= sample.count(",") else ","
    return [[c.strip() for c in r] for r in csv.reader(io.StringIO(raw_text), delimiter=delim)]


def rows_from_xlsx(data):
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    out = []
    for ws in wb.worksheets:
        for r in ws.iter_rows(values_only=True):
            out.append(["" if v is None else (str(int(v)) if isinstance(v, float) and v == int(v) else str(v)) for v in r])
    return out


def clean_phone(raw):
    raw = re.sub(r"^\s*(contact|phone|mobile)\s*:\s*", "", raw or "", flags=re.I)
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return "", False
    norm = normalize_phone(digits)
    ok = (norm.startswith("977") and len(norm) == 13) or (not norm.startswith("977") and 11 <= len(norm) <= 15)
    return (norm if ok else ""), ok


def parse_rows(rows, first_block_date):
    blocks, warnings = [], []
    block, cols = None, None
    seen = set()
    for i, r in enumerate(rows, start=1):
        r = list(r) + [""] * 20
        c0 = r[0].strip()
        rest_empty = not any(x.strip() for x in r[1:])
        m = SECTION_RE.match(c0)
        fb = FIRST_BLOCK_RE.match(c0)
        if (m or fb) and rest_empty:
            if m:
                day = date(int(m["year"]), MONTHS[m["month"][:3].lower()], 1)
                label = f"{day:%B %Y}"
            else:
                day, label = first_block_date, f"Before June (first sheet, dated {first_block_date:%d %b %Y})"
            block, cols = Block(label=label, day=day), None
            blocks.append(block)
            continue
        low = [x.strip().lower() for x in r]
        if c0.lower() == "name" and any(x.startswith("contact") for x in low):
            exp_i = next((k for k, x in enumerate(low) if x.startswith("expenditure")), None)
            rem = [k for k, x in enumerate(low) if x == "remarks"]
            cols = dict(
                name=0, phone=next(k for k, x in enumerate(low) if x.startswith("contact")),
                course=next((k for k, x in enumerate(low) if x.startswith("course")), 2),
                sched=rem[0] if rem else 3,
                total=next((k for k, x in enumerate(low) if x.startswith("total")), 4),
                paid=next((k for k, x in enumerate(low) if x == "paid"), 5),
                left=next((k for k, x in enumerate(low) if x == "left"), 6),
                exp=exp_i, exp_rem=(rem[1] if len(rem) > 1 else (exp_i + 1 if exp_i is not None else None)))
            if block is None:   # header without a title row
                block = Block(label="Unlabelled sheet", day=first_block_date)
                blocks.append(block)
            continue
        if block is None or cols is None or not any(x.strip() for x in r):
            continue

        name = re.sub(r"^\s*name\s*:\s*", "", r[cols["name"]], flags=re.I).strip()
        phone_raw = r[cols["phone"]].strip()
        course_raw = r[cols["course"]].strip()
        sched_raw = r[cols["sched"]].strip()
        total, paid, left = money(r[cols["total"]]), money(r[cols["paid"]]), money(r[cols["left"]])
        exp = money(r[cols["exp"]]) if cols["exp"] is not None else None
        exp_rem = r[cols["exp_rem"]].strip() if cols["exp_rem"] is not None else ""
        mid = " ".join(x.strip() for x in r[cols["left"] + 1:cols["exp"] if cols["exp"] else cols["left"] + 1] if x.strip())
        has_letters = bool(re.search(r"[A-Za-z]", name))
        phone_digits = re.sub(r"\D", "", phone_raw)

        if name and not has_letters:                 # stray number lines such as "109500 ... AI automation"
            warnings.append((i, f"Skipped a stray row that starts with a number ({name})."))
            continue
        is_totals = (not name and not phone_digits and not course_raw and not sched_raw
                     and total is not None and paid is not None)
        if is_totals:
            block.control = dict(total=total, paid=paid, left=left, expense=exp)
            continue

        is_student = bool((name or phone_digits) and (course_raw or total or paid)) or \
            bool(not name and not phone_digits and course_raw and (total or paid))
        if is_student:
            flags = []
            phone, ok = clean_phone(phone_raw)
            note_parts = []
            if phone_raw and not ok:
                flags.append(f"Phone '{phone_raw}' is not a valid number, left blank")
                note_parts.append(f"Original phone: {phone_raw}")
            if not phone_raw:
                flags.append("No phone number")
            if not name:
                name = "No name recorded"
                flags.append("No name in sheet")
            course = catalog.map_course(course_raw, total if total else paid)
            if not course_raw:
                flags.append("No course written")
            schedule = ""
            if sched_raw:
                if SCHEDULE_RE.search(sched_raw):
                    schedule = re.sub(r"\s+", " ", sched_raw)
                else:
                    note_parts.append(sched_raw)
            if mid:
                note_parts.append(mid)
            t, p = total or ZERO, paid or ZERO
            discount = ZERO
            if t == 0 and p > 0:
                t = p
                flags.append("Fee was blank, used the paid amount as the fee")
            elif t == 0 and p == 0:
                flags.append("Fee and paid are both 0 or blank")
            if left is not None:
                computed = t - p
                if computed > left:
                    discount = computed - left
                    if discount > Decimal("1"):
                        flags.append(f"'left' column implies a Rs. {discount:,.0f} discount")
                elif computed < left:
                    t = p + left
                    if left - computed > Decimal("1"):
                        flags.append(f"'left' column is more than fee minus paid; fee raised to Rs. {t:,.0f}")
            if p > t - discount:
                t = p + discount
                flags.append("Paid is more than the fee; fee raised to match")
            dropped = bool(DROP_RE.search(" ".join(note_parts)))
            key = (phone or name.lower(), course)
            if key in seen and (phone or name != "No name recorded"):
                flags.append("Possible duplicate of an earlier row (same person and course)")
            seen.add(key)
            block.students.append(StudentRow(
                row=i, name=name[:150], phone=phone, phone_raw=phone_raw, course=course, course_raw=course_raw,
                schedule=schedule[:80], note="; ".join(note_parts)[:300], total=t, paid=p, discount=discount,
                dropped=dropped, flags=flags))
            for f in flags:
                warnings.append((i, f"{name}: {f}"))
        if exp is not None and exp > 0:
            block.expenses.append(ExpenseRow(i, exp, exp_rem[:250] or "(no remark)", catalog.map_expense(exp_rem)))
    return ParseResult(blocks, warnings)


def parse_upload(filename, data, first_block_date):
    if filename.lower().endswith((".xlsx", ".xlsm")):
        rows = rows_from_xlsx(data)
    else:
        text = data.decode("utf-8-sig", errors="replace")
        rows = read_rows(text)
    return parse_rows(rows, first_block_date)


def summarise(result):
    """Plain dict for the preview screen (JSON-serialisable)."""
    out = []
    for b in result.blocks:
        s_total = sum((s.total - s.discount for s in b.students), ZERO)
        s_paid = sum((s.paid for s in b.students), ZERO)
        s_exp = sum((e.amount for e in b.expenses), ZERO)
        c = b.control
        out.append(dict(
            label=b.label, day=b.day.isoformat(), students=len(b.students), expenses=len(b.expenses),
            fee=str(s_total), paid=str(s_paid), pending=str(s_total - s_paid), expense=str(s_exp),
            sheet_fee=str(c.get("total")) if c else None, sheet_paid=str(c.get("paid")) if c else None,
            sheet_expense=str(c.get("expense")) if c and c.get("expense") is not None else None))
    return out


def sha(data):
    return hashlib.sha256(data).hexdigest()


@transaction.atomic
def run_import(result, user, run):
    counts = Counter()
    courses, batches = {}, {}
    fees_by_course = defaultdict(list)
    with audit_suppressed():
        imp_n = Payment.objects.filter(receipt_no__startswith="IMP-").count()
        for b in result.blocks:
            for s in b.students:
                course = courses.get(s.course)
                if course is None:
                    course, new = Course.objects.get_or_create(name=s.course)
                    if new:
                        counts["courses created"] += 1
                    courses[s.course] = course
                if s.total - s.discount > 0:
                    fees_by_course[course.pk].append(s.total - s.discount)
                batch = None
                if s.schedule:
                    key = (course.pk, s.schedule.lower())
                    batch = batches.get(key)
                    if batch is None:
                        batch, new = Batch.objects.get_or_create(
                            course=course, name=s.schedule[:80], defaults={"schedule": s.schedule, "is_open": False})
                        counts["batches created"] += bool(new)
                        batches[key] = batch
                student = None
                if s.phone:
                    student = Student.objects.filter(phone_idx=phone_index(s.phone)).first()
                if student is None:
                    student = Student.objects.create(
                        full_name=s.name, phone=s.phone, joined_on=b.day, import_run=run,
                        status=Student.Status.DROPPED if s.dropped else Student.Status.ACTIVE,
                        notes=s.note, created_by=user)
                    counts["students created"] += 1
                else:
                    counts["existing students reused"] += 1
                enr = Enrollment.objects.create(
                    student=student, course=course, batch=batch, enrolled_on=b.day, total_fee=s.total,
                    discount=s.discount, note=s.note[:300],
                    status=Enrollment.Status.DROPPED if s.dropped else Enrollment.Status.ACTIVE,
                    created_by=user, import_run=run)
                counts["enrolments created"] += 1
                if s.paid > 0:
                    imp_n += 1
                    Payment.objects.create(
                        enrollment=enr, amount=s.paid, date=b.day, method=Payment.Method.OTHER,
                        receipt_no=f"IMP-{b.day.year}-{imp_n:04d}", note="Imported from spreadsheet",
                        received_by=user, import_run=run)
                    counts["payments created"] += 1
            Expense.objects.bulk_create([
                Expense(date=b.day, category=e.category, amount=e.amount, description=e.remark,
                        created_by=user, import_run=run) for e in b.expenses])
            counts["expenses created"] += len(b.expenses)
        for course in courses.values():       # sensible default fee = most common fee actually charged
            fees = fees_by_course.get(course.pk)
            if fees and course.default_fee == 0:
                course.default_fee = Counter(fees).most_common(1)[0][0]
                course.save(update_fields=["default_fee", "updated_at"])
    log_action("IMPORT", detail=f"Spreadsheet import '{run.filename}': " + ", ".join(f"{v} {k}" for k, v in counts.items()),
               model="ImportRun", object_id=str(run.pk))
    return dict(counts)


@transaction.atomic
def rollback(run):
    students = Student.objects.filter(import_run=run)
    foreign = Enrollment.objects.filter(student__in=students).exclude(import_run=run).exists() or \
        Payment.objects.filter(enrollment__student__in=students).exclude(import_run=run).exists()
    if foreign:
        raise ValidationError("Some imported students have newer enrolments or payments, so the import cannot be undone safely.")
    with audit_suppressed():
        Payment.objects.filter(import_run=run).delete()
        Enrollment.objects.filter(import_run=run).delete()
        Expense.objects.filter(import_run=run).delete()
        students.delete()
    run.status = ImportRun.Status.ROLLED_BACK
    run.save(update_fields=["status"])
    log_action("IMPORT", detail=f"Undid import '{run.filename}'", model="ImportRun", object_id=str(run.pk))
