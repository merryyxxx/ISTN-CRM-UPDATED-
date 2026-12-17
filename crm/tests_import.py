import io
import json
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from crm import catalog, importer
from crm.models import Course, Enrollment, Expense, ImportRun, Payment, Student

User = get_user_model()
H1 = ["Name", "Contact Number", "Course of Interest", "Remarks", "Total Fee", "paid", "left", "", "", "EXPENDITURE", "REMARKS"]
H2 = H1 + ["", "", "NET", "LEFT"]

# Rows copied (shortened) from the real monthly sheets: the messy cases are the point.
ROWS = [
    ["NEW ENROLLMENTS 2026"], H1,
    ["Sahil Bajracharya", "9803840746", "Graphic designing", " ", "8000", "8000", "0", "", "", "1000", "daraz"],
    ["Laxmi prasad sapkota", "9842090338", "Digital marketing 15 days", "Online: 7-8 pm", "2000", "2000", "0", " ", "", "1800", "visitng card"],
    ["Santosh Lama", "9808252733", "Digital + Graphic", "", "7000", "7000", "", "", "", "2000", "Manoj Sir"],
    ["Shrestha Sarbhanam Arsu", "41 798561625", "Digital + Graphic", "online: 7-8 pm", "3000", "3000", "", "", "", "8000", "Suraj Joshi refund"],
    ["Dharmik Poudel", "9744477278", "Graphic designing", "Online: 7-8 pm", "3000", "3000", "", "", "left due to problem", "1000", "acc opening nil pashan"],
    ["Jenifer Ansari", "9829728815", "Digital + Graphic", "online: 8-9 pm", "11000", "10000", "", "", "", "1500", "refund"],
    ["Suraj Magar", "", "", "", "", "4000", "0", "", "old student", "450", "keys+food"],
    ["Satakshi Pal", "9769011769", "Graphic Designing", "online: 8:30 to 9:30 pm", "", "1000", "", "", "changed her mind", "230", "fruit jam"],
    ["", "", "", "", "", "", "", "", "", "50000", "Sameer"],
    ["", "", "", "", "", "", "", "", "", "1500"],
    ["", "", "", "", "300987", "289488", "0", "", "", "132678", "156810"],
    ["109500", "", "", "AI automation"],
    ["34000", "cash", "", "48000"],
    ["JUNE 2026 ENROLLMENT"], H2,
    ["Chiranjivi Sharma", " 984-9834976", "AI automation", "8-9 PM Online", "3500", "3500", "0", "", "", "350", "foods"],
    ["Sweekar bishwokarma", "976-4482921", "digital marketing 2 months ", "8-9 AM ", "12999", "7500", "2700", "", "", "1500", "petrol"],
    ["Kishor Bhatta", "9768912654", "", "", "15000", "15000", "0"],
    ["Rajesh Kumar Sharma", "9822222128", "Digital marketing with AI", "", "12999", "5000", "8000"],
    ["Ajay Rajbanshi", "980-6013005", "1.5 months", "", "3999", "3999", "0", "", "", "170", "foods"],
    ["Nahakul Rawal", "9707790162", "Data Science", "7:30 - 9 pm ", "15000", "5000", ""],
    ["Zarathos chamling Rai", "", "3 months Data Science", "rojan sir class", "15000", "15000", "0", "", "", "400", "foods"],
    ["Yubraj Kawar", "", "Data Science 1.5 months", "8-9 PM", "3999", "3900", "0"],
    ["", "", "", "", "455877", "411980", "31100", "", "", "228152"],
    ["JULY 2026 ENROLLMENT"], H2,
    ["Kumar Shrestha", "672) 552-1052", "Digital marketing with AI", "8-9 AM ", "12999", "12999", "0", "", "", "15000", "aryan"],
    ["Asish Parsai", "80-6502-8904", "cyber secuirty", "recorded classes", "15000", "5000", "10000"],
    ["Rajendra", "UK", "Digital marketing with AI", "9-10 PM", "12999", "12999", "0"],
    ["", "984-8352808", "n8n Automation", "8-9 PM ", "3500", "3500", "0"],
    ["Sarfu Alam Ansari", "", "cyber security ", "6:30-8 AM", "", ""],
    ["Rajkishor Mukhiya Majhi", "9816389441", "cyber security ", "6:30-8 AM", "", "5000"],
    ["AUGUST  2026 ENROLLMENT"], H2,
    ["Sujan Sigdel", "", "Python programming ", "", "2000", "2000", "0"],
    ["Madhu Paudel", "", "Python Programming", "8-9 PM Online", "2000", "2000", "-"],
    ["Sujan Sigdel", "", "Python Programming", "8-9 PM Online", "2000", "2000", "0"],
    ["Sushmita Rai", "", "Data Science 1.5 months", "8-9 PM", "3999", "1000", "2999", "will pay on august 15"],
    ["Arbin Yadav", "980-8418084", "Digital marketing with AI", "9-10 PM", "0", "0", "0"],
    ["SEPTEMBER  2026 ENROLLMENT"], H2,
    ["Name: Nabin Dhungel", "Contact: 9841362503", "Python programming", "9-10 PM ", "2000", "2000", "0"],
    ["Aakash Aryal", "", "2 months Digital marketing ", "10000", "12999", "2000", "11000"],
    ["Feshan Udash", "9761376323", "Python programming", "9-10 PM ", "2000", "2000", "0"],
    ["Feshan Udash", "9761376323", "n8n automation", "8-9 PM ", "3500", "3500", "0"],
    ["SEPTEMBER  2026 ENROLLMENT"], H2,
    ["Om Bahadur Kumal", "9702654630", "Graphic 10 days", "8-9 PM ", "999", "500", "499"],
    ["October 2026"], H2,
    ["Dipak Shahu", "9826598525", "AI/ML with Data Science using Python", "", "15000", "5000", "10000"],
    ["November 2026"], H2,
    ["", "", "", "", "", "", "", "", "", "6000", "Nishan"],
    ["", "", "n8n Recording only", "just recorded videos ", "2000", "2000", "0", "", "", "15000", "anish"],
    ["", "", "", "", "111998", "41749", "70250"],
]
FIRST = date(2026, 5, 1)


def tsv_bytes(rows=None):
    return "\n".join("\t".join(r) for r in (rows or ROWS)).encode()


def S(result, label_part, name):
    for b in result.blocks:
        if label_part in b.label:
            for s in b.students:
                if s.name == name:
                    return s
    raise AssertionError(f"{name} not found")


class CatalogTests(TestCase):
    def test_course_mapping(self):
        m = catalog.map_course
        self.assertEqual(m("Digital + Graphic"), catalog.DM_GRAPHIC)
        self.assertEqual(m("Digital 15 days"), catalog.DM_15)
        self.assertEqual(m("Digital marketing with AI + SEO"), catalog.DM_AI)
        self.assertEqual(m("Digital marekting 2 months"), catalog.DM_AI)
        self.assertEqual(m("Digital markeitng with AI"), catalog.DM_AI)
        self.assertEqual(m("Graphic 10 days"), catalog.GRAPHIC)
        self.assertEqual(m("AI automation"), catalog.N8N)
        self.assertEqual(m("n8n Recording only"), catalog.N8N)
        self.assertEqual(m("1.5 months Data Science"), catalog.DS_15)
        self.assertEqual(m("1.5 months"), catalog.DS_15)
        self.assertEqual(m("Data Science", 15000), catalog.DS_3)
        self.assertEqual(m("Data Science", 3999), catalog.DS_15)
        self.assertEqual(m("data science 3 months "), catalog.DS_3)
        self.assertEqual(m("AI/ML"), catalog.AIML)
        self.assertEqual(m("cyber secuirty"), catalog.CYBER)
        self.assertEqual(m(""), catalog.UNSPECIFIED)
        self.assertEqual(m("Python programming"), catalog.PYTHON)

    def test_expense_categories(self):
        e = catalog.map_expense
        self.assertEqual((e("salary"), e("rent"), e("Suraj Joshi refund"), e("foods 12th/13th")),
                         ("SALARY", "RENT", "REFUND", "FOOD"))
        self.assertEqual((e("dollar load "), e("Himalayn host"), e("wifi"), e("teacher n8n")),
                         ("SOFTWARE", "SOFTWARE", "INTERNET", "INSTRUCTOR"))
        self.assertEqual((e("Sameer"), e("nil pashan"), e("")), ("OTHER", "OTHER", "OTHER"))


class ParserTests(TestCase):
    def setUp(self):
        self.r = importer.parse_rows(ROWS, FIRST)

    def test_blocks_and_dates(self):
        days = [(b.label.split()[0], b.day) for b in self.r.blocks]
        self.assertEqual(len(self.r.blocks), 8)
        self.assertEqual(self.r.blocks[0].day, FIRST)
        self.assertEqual([b.day for b in self.r.blocks[1:]], [date(2026, m, 1) for m in (6, 7, 8, 9, 9, 10, 11)])
        self.assertEqual([len(b.students) for b in self.r.blocks], [8, 8, 6, 5, 4, 1, 1, 1])

    def test_totals_rows_and_stray_rows_are_not_students(self):
        b0 = self.r.blocks[0]
        self.assertEqual(b0.control["total"], Decimal("300987"))
        self.assertEqual(b0.control["expense"], Decimal("132678"))
        self.assertTrue(any("stray row" in w[1] for w in self.r.warnings))
        self.assertEqual(self.r.blocks[1].control["paid"], Decimal("411980"))

    def test_expenses_on_student_rows_and_alone(self):
        b0 = self.r.blocks[0]
        self.assertEqual(len(b0.expenses), 10)
        self.assertEqual(sum(e.amount for e in b0.expenses), Decimal("67480"))
        self.assertEqual([e.category for e in b0.expenses][:3], ["OTHER", "MARKETING", "OTHER"])   # "visiting card" is marketing
        cats = {e.remark: e.category for b in self.r.blocks for e in b.expenses}
        self.assertEqual(cats["Suraj Joshi refund"], "REFUND")
        self.assertEqual(cats["foods"], "FOOD")
        self.assertEqual(cats["(no remark)"], "OTHER")
        nov = self.r.blocks[-1]
        self.assertEqual(sorted(e.amount for e in nov.expenses), [Decimal("6000"), Decimal("15000")])

    def test_phone_cleaning(self):
        self.assertEqual(S(self.r, "June", "Chiranjivi Sharma").phone, "9779849834976")
        self.assertEqual(S(self.r, "Before", "Shrestha Sarbhanam Arsu").phone, "41798561625")  # foreign number kept
        kumar = S(self.r, "July", "Kumar Shrestha")
        self.assertEqual(kumar.phone, "")
        self.assertIn("672) 552-1052", kumar.note)
        self.assertEqual(S(self.r, "July", "Asish Parsai").phone, "")
        self.assertEqual(S(self.r, "July", "Rajendra").phone, "")
        self.assertEqual(S(self.r, "September", "Nabin Dhungel").phone, "9779841362503")  # "Name:" / "Contact:" labels

    def test_amount_rules(self):
        sw = S(self.r, "June", "Sweekar bishwokarma")
        self.assertEqual((sw.total, sw.paid, sw.discount), (Decimal("12999"), Decimal("7500"), Decimal("2799")))
        self.assertEqual(S(self.r, "June", "Rajesh Kumar Sharma").total, Decimal("13000"))   # left implies 1 rupee more
        yk = S(self.r, "June", "Yubraj Kawar")
        self.assertEqual(yk.discount, Decimal("99"))
        nr = S(self.r, "June", "Nahakul Rawal")                                  # left blank -> fee minus paid
        self.assertEqual((nr.total - nr.discount - nr.paid), Decimal("10000"))
        sm = S(self.r, "Before", "Suraj Magar")
        self.assertEqual((sm.total, sm.paid, sm.course), (Decimal("4000"), Decimal("4000"), catalog.UNSPECIFIED))
        self.assertEqual(S(self.r, "July", "Rajkishor Mukhiya Majhi").total, Decimal("5000"))
        self.assertEqual(S(self.r, "Before", "Satakshi Pal").total, Decimal("1000"))
        mp = S(self.r, "August", "Madhu Paudel")
        self.assertEqual(mp.total - mp.discount - mp.paid, 0)                     # "-" means 0 left

    def test_courses_schedules_and_notes(self):
        self.assertEqual(S(self.r, "June", "Ajay Rajbanshi").course, catalog.DS_15)
        self.assertEqual(S(self.r, "June", "Nahakul Rawal").course, catalog.DS_3)
        z = S(self.r, "June", "Zarathos chamling Rai")
        self.assertEqual((z.schedule, z.note), ("", "rojan sir class"))             # not a timing: kept as a note
        self.assertEqual(S(self.r, "June", "Sweekar bishwokarma").schedule, "8-9 AM")
        self.assertEqual(S(self.r, "July", "Asish Parsai").schedule, "recorded classes")
        self.assertIn("will pay on august 15", S(self.r, "August", "Sushmita Rai").note)
        self.assertEqual(S(self.r, "Before", "Laxmi prasad sapkota").course, catalog.DM_15)
        self.assertEqual(S(self.r, "October", "Dipak Shahu").course, catalog.AIML)

    def test_flags_and_status(self):
        self.assertTrue(S(self.r, "Before", "Dharmik Poudel").dropped)
        self.assertTrue(S(self.r, "Before", "Satakshi Pal").dropped)
        self.assertFalse(S(self.r, "Before", "Sahil Bajracharya").dropped)
        unnamed = [s for b in self.r.blocks for s in b.students if s.name == "No name recorded"]
        self.assertEqual(len(unnamed), 2)                                           # July (phone only) and Nov (course only)
        self.assertTrue(any("both 0 or blank" in f for f in S(self.r, "July", "Sarfu Alam Ansari").flags))
        aug = self.r.blocks[3].students
        self.assertTrue(any("duplicate" in f for f in [f for s in aug if s.name == "Sujan Sigdel" for f in s.flags]))

    def test_summary_matches_rows(self):
        summ = importer.summarise(self.r)
        self.assertEqual(summ[0]["students"], 8)
        self.assertEqual(Decimal(summ[0]["paid"]), Decimal("8000") + 2000 + 7000 + 3000 + 3000 + 10000 + 4000 + 1000)
        self.assertEqual(summ[0]["sheet_fee"], "300987.00")

    def test_tsv_and_csv_and_xlsx_inputs(self):
        via_tsv = importer.parse_upload("a.tsv", tsv_bytes(), FIRST)
        self.assertEqual([len(b.students) for b in via_tsv.blocks], [8, 8, 6, 5, 4, 1, 1, 1])
        import csv
        buf = io.StringIO()
        csv.writer(buf).writerows(ROWS)
        via_csv = importer.parse_upload("a.csv", buf.getvalue().encode(), FIRST)
        self.assertEqual([len(b.students) for b in via_csv.blocks], [8, 8, 6, 5, 4, 1, 1, 1])
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        for r in ROWS:
            ws.append([int(c) if c.isdigit() and len(c) < 8 else c for c in r])
        out = io.BytesIO()
        wb.save(out)
        via_xlsx = importer.parse_upload("a.xlsx", out.getvalue(), FIRST)
        self.assertEqual([len(b.students) for b in via_xlsx.blocks], [8, 8, 6, 5, 4, 1, 1, 1])


class ImportRunTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("own", password="Str0ng-pass-123", role="OWNER")

    def run_it(self):
        res = importer.parse_rows(ROWS, FIRST)
        run = ImportRun.objects.create(filename="t.tsv", sha256="x" * 64)
        return res, run, importer.run_import(res, self.owner, run)

    def test_import_numbers(self):
        res, run, counts = self.run_it()
        rows = sum(len(b.students) for b in res.blocks)
        self.assertEqual(counts["enrolments created"], rows)
        self.assertEqual(counts["students created"], rows - 1)        # Feshan Udash: one person, two courses
        paid = sum(s.paid for b in res.blocks for s in b.students)
        self.assertEqual(sum(p.amount for p in Payment.objects.all()), paid)
        expected_balance = sum(s.total - s.discount - s.paid for b in res.blocks for s in b.students)
        self.assertEqual(sum(e.balance for e in Enrollment.objects.all()), expected_balance)
        self.assertEqual(Expense.objects.count(), sum(len(b.expenses) for b in res.blocks))
        self.assertTrue(Payment.objects.filter(receipt_no="IMP-2026-0001").exists())
        fe = Student.objects.get(full_name="Feshan Udash")
        self.assertEqual(fe.enrollments.count(), 2)
        self.assertEqual(Student.objects.get(full_name="Chiranjivi Sharma").phone, "9779849834976")

    def test_course_default_fee_learned_from_data(self):
        self.run_it()
        self.assertEqual(Course.objects.get(name=catalog.PYTHON).default_fee, Decimal("2000"))
        self.assertEqual(Course.objects.get(name=catalog.DM_15).default_fee, Decimal("2000"))

    def test_dropped_students_leave_the_pending_list(self):
        from crm import services
        self.run_it()
        pending = {e.student.full_name for e in services.pending_enrollments()}
        self.assertNotIn("Satakshi Pal", pending)
        self.assertIn("Nahakul Rawal", pending)
        self.assertEqual(Enrollment.objects.get(student__full_name="Dharmik Poudel").status, "DROPPED")

    def test_no_audit_flood_but_one_summary(self):
        from crm.models import AuditLog
        self.run_it()
        self.assertEqual(AuditLog.objects.filter(action="CREATE").exclude(model="User").count(), 0)
        self.assertEqual(AuditLog.objects.filter(action="IMPORT").count(), 1)

    def test_rollback(self):
        res, run, counts = self.run_it()
        importer.rollback(run)
        self.assertEqual((Student.objects.count(), Enrollment.objects.count(), Payment.objects.count(), Expense.objects.count()), (0, 0, 0, 0))

    def test_rollback_refused_if_changed_after_import(self):
        from crm import services
        res, run, counts = self.run_it()
        e = Enrollment.objects.get(student__full_name="Nahakul Rawal")
        services.record_payment(e, "500", "CASH", self.owner)
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            importer.rollback(run)
        self.assertEqual(Student.objects.count() > 0, True)

    def test_existing_student_is_reused_not_duplicated(self):
        Student.objects.create(full_name="Sahil B", phone="9803840746")
        self.run_it()
        self.assertEqual(Student.objects.filter(phone_idx=Student.objects.get(full_name="Sahil B").phone_idx).count(), 1)

    def test_web_flow_preview_import_duplicate_guard_undo(self):
        self.client.force_login(self.owner)
        up = lambda: SimpleUploadedFile("sheet.tsv", tsv_bytes())
        r = self.client.post(reverse("crm:import_index"), {"file": up(), "first_block_date": "2026-05-01"})
        self.assertEqual(r.status_code, 302)
        run = ImportRun.objects.get()
        self.assertEqual(run.status, "PREVIEW")
        page = self.client.get(r["Location"])
        self.assertContains(page, "Month by month")
        self.assertEqual(Student.objects.count(), 0)                      # preview writes nothing
        r = self.client.post(reverse("crm:import_run", args=[run.pk]))
        run.refresh_from_db()
        self.assertEqual((run.status, run.raw), ("DONE", ""))             # raw upload wiped
        self.assertGreater(Student.objects.count(), 20)
        r = self.client.post(reverse("crm:import_index"), {"file": up(), "first_block_date": "2026-05-01"})
        self.assertEqual(r.status_code, 200)                              # same file again is refused
        self.assertContains(r, "already imported")
        self.client.post(reverse("crm:import_undo", args=[run.pk]))
        self.assertEqual(Student.objects.count(), 0)

    def test_only_owner_can_import(self):
        for role in ("COUNSELLOR", "ACCOUNTANT"):
            u = User.objects.create_user("u_" + role, password="Str0ng-pass-123", role=role)
            self.client.force_login(u)
            self.assertEqual(self.client.get(reverse("crm:import_index")).status_code, 403)

    def test_command_dry_run(self):
        import tempfile
        from django.core.management import call_command
        with tempfile.NamedTemporaryFile("wb", suffix=".tsv", delete=False) as f:
            f.write(tsv_bytes())
        out = io.StringIO()
        call_command("import_sheets", f.name, "--dry-run", stdout=out)
        self.assertIn("Dry run", out.getvalue())
        self.assertEqual(Student.objects.count(), 0)
        call_command("import_sheets", f.name, stdout=io.StringIO())
        self.assertGreater(Student.objects.count(), 20)
