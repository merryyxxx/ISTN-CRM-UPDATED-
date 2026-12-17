import io
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from crm import billing, services
from crm.models import AuditLog, Batch, Course, Enrollment, Student

try:
    import pypdf
except ImportError:          # text checks are skipped where pypdf is not installed
    pypdf = None

User = get_user_model()


def pdf_text(data):
    reader = pypdf.PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() for page in reader.pages)


class BillTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("own", password="Str0ng-pass-123", role="OWNER")
        self.couns = User.objects.create_user("cou", password="Str0ng-pass-123", role="COUNSELLOR")
        self.dm = Course.objects.create(name="Digital Marketing with AI")
        self.n8n = Course.objects.create(name="n8n Automation")
        self.batch = Batch.objects.create(course=self.dm, name="Morning", schedule="8-9 AM Online")
        today = date.today()
        self.s = Student.objects.create(full_name="Ram Shrestha", phone="9811111111")
        self.e1 = Enrollment.objects.create(student=self.s, course=self.dm, batch=self.batch, total_fee=Decimal("12999"),
                                            discount=Decimal("1000"), enrolled_on=today - timedelta(days=45))
        services.create_installment_plan(self.e1, 3, today - timedelta(days=15), 30)
        self.p1 = services.record_payment(self.e1, "5000", "ESEWA", self.owner)
        services.record_payment(self.e1, "1500", "CASH", self.owner)
        self.e2 = Enrollment.objects.create(student=self.s, course=self.n8n, total_fee=Decimal("3500"), enrolled_on=today,
                                            due_date=today + timedelta(days=5))
        services.record_payment(self.e2, "1000", "CASH", self.owner)
        self.client.force_login(self.owner)

    def get(self, name, pk, **params):
        return self.client.get(reverse(name, args=[pk]), params)

    def test_course_bill_is_a_pdf_with_the_right_numbers(self):
        r = self.get("crm:enrollment_bill", self.e1.pk)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))
        self.assertIn("inline", r["Content-Disposition"])
        self.assertRegex(r["Content-Disposition"], r'bill_Ram-Shrestha_Digital-Marketing-with-AI_\d{8}\.pdf')
        if pypdf:
            text = pdf_text(r.content)
            for expected in ("Rs. 12,999", "Rs. 1,000", "Rs. 11,999", "Rs. 6,500", "Rs. 5,499",
                             "Balance due for clearance", "AMOUNT TO PAY TO CLEAR YOUR FEE",
                             "ISTN-", "Installment 1", "IT Skills Training Nepal", "PAN: 153502101"):
                self.assertIn(expected, text)

    def test_download_flag_makes_it_an_attachment(self):
        r = self.get("crm:enrollment_bill", self.e1.pk, download=1)
        self.assertIn("attachment", r["Content-Disposition"])

    def test_statement_covers_all_current_courses_with_grand_totals(self):
        r = self.get("crm:student_bill", self.s.pk)
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
        if pypdf:
            text = pdf_text(r.content)
            self.assertIn("Digital Marketing with AI", text)
            self.assertIn("n8n Automation", text)
            self.assertIn("Rs. 15,499", text)      # 11,999 + 3,500
            self.assertIn("Rs. 7,500", text)       # 6,500 + 1,000
            self.assertIn("Rs. 7,999", text)       # amount to clear everything
            self.assertIn("Next due: Rs. 2,500", text)   # n8n due in 5 days is the earliest

    def test_dropped_enrolments_are_left_out_of_the_statement(self):
        self.e2.status = "DROPPED"
        self.e2.save()
        r = self.get("crm:student_bill", self.s.pk)
        if pypdf:
            text = pdf_text(r.content)
            self.assertNotIn("n8n Automation", text)
            self.assertIn("Rs. 5,499", text)
            self.assertNotIn("Rs. 7,999", text)

    def test_student_with_nothing_to_bill_is_sent_back(self):
        nobody = Student.objects.create(full_name="Never Enrolled", phone="9844444444")
        r = self.get("crm:student_bill", nobody.pk)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], reverse("crm:student_detail", args=[nobody.pk]))

    def test_fully_paid_bill_says_no_dues(self):
        services.record_payment(self.e2, "2500", "KHALTI", self.owner)
        r = self.get("crm:enrollment_bill", self.e2.pk)
        if pypdf:
            text = pdf_text(r.content)
            self.assertIn("NO DUES", text)
            self.assertIn("Fully paid", text)
            self.assertNotIn("AMOUNT TO PAY", text)

    def test_voided_payments_do_not_count_as_paid(self):
        self.p1.is_void = True
        self.p1.save()
        if pypdf:
            text = pdf_text(self.get("crm:enrollment_bill", self.e1.pk).content)
            self.assertIn("Rs. 1,500", text)                 # only the remaining receipt is paid
            self.assertIn("Rs. 10,499", text)                # 11,999 - 1,500
            self.assertNotIn("ESEWA", text.upper().replace("ESEWA / KHALTI", ""))

    def test_amount_due_now_and_installment_labels(self):
        today = date.today()
        e = Enrollment.objects.create(student=self.s, course=self.n8n, total_fee=Decimal("9000"), enrolled_on=today - timedelta(days=60))
        services.create_installment_plan(e, 4, today - timedelta(days=25), 10)   # -25, -15, -5 overdue, +5 upcoming
        if pypdf:
            text = pdf_text(self.get("crm:enrollment_bill", e.pk).content)
            self.assertIn("Due now: Rs. 6,750", text)
            self.assertEqual(text.count("Overdue"), 3)
            self.assertIn("Upcoming", text)
        e2 = Enrollment.objects.create(student=Student.objects.create(full_name="Due Today", phone="9877777777"), course=self.n8n,
                                       total_fee=Decimal("2000"), enrolled_on=today)
        services.create_installment_plan(e2, 2, today, 30)                       # first installment falls due today
        if pypdf:
            text = pdf_text(self.get("crm:enrollment_bill", e2.pk).content)
            self.assertIn("Due today", text)
            self.assertIn("Due now: Rs. 1,000", text)

    @override_settings(INSTITUTE_PAYMENT_INFO="eSewa: 9807960480 | Bank: ISTN A/C 123")
    def test_payment_instructions_only_when_money_is_due(self):
        if pypdf:
            due = pdf_text(self.get("crm:enrollment_bill", self.e1.pk).content)
            self.assertIn("How to pay", due)
            self.assertIn("eSewa: 9807960480", due)
            self.assertIn("Bank: ISTN A/C 123", due)
            services.record_payment(self.e2, "2500", "CASH", self.owner)
            paid = pdf_text(self.get("crm:enrollment_bill", self.e2.pk).content)
            self.assertNotIn("How to pay", paid)

    def test_awkward_names_do_not_break_the_pdf(self):
        for name in ('Ram & Sons <b>bold</b> "quoted"', "Siti O'Neil’s – naïve café", "राम श्रेष्ठ Shrestha", "名前 test"):
            st = Student.objects.create(full_name=name, phone="98" + str(abs(hash(name)) % 10 ** 8).zfill(8))
            e = Enrollment.objects.create(student=st, course=self.n8n, total_fee=Decimal("100"), enrolled_on=date.today())
            r = self.get("crm:enrollment_bill", e.pk)
            self.assertEqual((r.status_code, r.content[:4]), (200, b"%PDF"), name)
        self.assertEqual(billing.t("राम Ram"), "?? Ram".replace("??", "???"))  # one '?' per character that cannot be drawn
        self.assertEqual(billing.t("A & B <c>"), "A &amp; B &lt;c&gt;")
        self.assertEqual(billing.t("it’s – ok"), "it’s – ok")

    def test_money_formatting(self):
        self.assertEqual(billing.rs(Decimal("12999")), "Rs. 12,999")
        self.assertEqual(billing.rs(Decimal("1499.34")), "Rs. 1,499.34")
        self.assertEqual(billing.rs(0), "Rs. 0")

    def test_access_and_audit(self):
        self.client.force_login(self.couns)                                  # counsellors can see fees
        self.assertEqual(self.get("crm:enrollment_bill", self.e1.pk).status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action="EXPORT", detail="Fee bill PDF").exists())
        self.get("crm:student_bill", self.s.pk)
        self.assertTrue(AuditLog.objects.filter(action="EXPORT", detail="Fee statement PDF").exists())
        self.client.logout()
        r = self.get("crm:enrollment_bill", self.e1.pk)
        self.assertEqual(r.status_code, 302)
        self.assertIn("/accounts/login/", r["Location"])
        self.client.force_login(self.owner)
        self.assertEqual(self.get("crm:enrollment_bill", 99999).status_code, 404)
        self.assertEqual(self.get("crm:student_bill", 99999).status_code, 404)

    def test_buttons_are_on_the_pages(self):
        bill = reverse("crm:enrollment_bill", args=[self.e1.pk])
        self.assertContains(self.get("crm:enrollment_detail", self.e1.pk), bill)
        self.assertContains(self.get("crm:student_detail", self.s.pk), reverse("crm:student_bill", args=[self.s.pk]))
        self.assertContains(self.client.get(reverse("crm:pending_fees")), bill)
