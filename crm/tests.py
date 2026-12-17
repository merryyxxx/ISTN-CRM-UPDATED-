import hashlib
import hmac
import json
from datetime import date, timedelta
from decimal import Decimal

import pyotp
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from config.crypto import normalize_phone, phone_index
from crm import services, voice, whatsapp
from crm.models import (AuditLog, Course, Enrollment, Installment, Lead, MessageLog, Payment, Student)

User = get_user_model()


def mk_user(name, role):
    return User.objects.create_user(name, password="Str0ng-pass-123", role=role)


class Base(TestCase):
    def setUp(self):
        self.owner = mk_user("owner", "OWNER")
        self.counsellor = mk_user("couns", "COUNSELLOR")
        self.accountant = mk_user("acct", "ACCOUNTANT")
        self.dm = Course.objects.create(name="Digital Marketing", default_fee=Decimal("20000"))
        self.py = Course.objects.create(name="Python", default_fee=Decimal("30000"))

    def student(self, name="Ram Shrestha", phone="9841234567"):
        return Student.objects.create(full_name=name, phone=phone)

    def enrol(self, student=None, course=None, fee="20000", disc="0", due=None):
        return Enrollment.objects.create(student=student or self.student(), course=course or self.dm,
                                         total_fee=Decimal(fee), discount=Decimal(disc), due_date=due)


class CryptoTests(Base):
    def test_phone_normalisation(self):
        for raw in ("9841234567", "+977 9841234567", "977-984-1234567", "09841234567", "00977 9841234567"):
            self.assertEqual(normalize_phone(raw), "9779841234567", raw)

    def test_sensitive_fields_are_encrypted_at_rest(self):
        s = Student.objects.create(full_name="Sita", phone="9812345678", id_number="12-34-56", address="Gairidhara")
        with connection.cursor() as c:
            c.execute("select phone, id_number, address from crm_student where id=%s", [s.pk])
            row = c.fetchone()
        for v in row:
            self.assertTrue(v.startswith("enc1:"))
            self.assertNotIn("9812345678", v)
        s.refresh_from_db()
        self.assertEqual((s.phone, s.id_number, s.address), ("9779812345678", "12-34-56", "Gairidhara"))

    def test_blind_index_lookup(self):
        s = self.student()
        self.assertEqual(Student.objects.get(phone_idx=phone_index("+977 984-123-4567")).pk, s.pk)
        self.assertEqual(services.find_students(phone="09841234567"), [s])


class FeeTests(Base):
    def test_balance_and_void(self):
        e = self.enrol(fee="20000", disc="2000")
        p1 = services.record_payment(e, "5000", "CASH", self.owner)
        services.record_payment(e, "3000", "ESEWA", self.owner)
        self.assertEqual(e.balance, Decimal("10000"))
        p1.is_void = True
        p1.save()
        self.assertEqual(Enrollment.objects.with_balance().get(pk=e.pk).balance_db, Decimal("15000"))
        self.assertEqual(e.balance, Decimal("15000"))

    def test_overpayment_and_zero_rejected(self):
        e = self.enrol(fee="1000")
        with self.assertRaises(ValidationError):
            services.record_payment(e, "1001", "CASH", self.owner)
        with self.assertRaises(ValidationError):
            services.record_payment(e, "0", "CASH", self.owner)

    def test_receipt_numbers_sequential_and_unique(self):
        e = self.enrol()
        a = services.record_payment(e, "100", "CASH", self.owner)
        b = services.record_payment(e, "100", "CASH", self.owner)
        self.assertNotEqual(a.receipt_no, b.receipt_no)
        self.assertTrue(a.receipt_no.endswith("-0001") and b.receipt_no.endswith("-0002"))

    def test_installments_and_due_status(self):
        e = self.enrol(fee="30000")
        today = date.today()
        services.create_installment_plan(e, 3, today - timedelta(days=5), 30)
        self.assertEqual(sum(i.amount for i in e.installments.all()), Decimal("30000"))
        st = services.due_status(e, today)
        self.assertEqual(st.due_now, Decimal("10000.00"))
        self.assertEqual(st.days_overdue, 5)
        services.record_payment(e, "10000", "CASH", self.owner)
        st = services.due_status(e, today)
        self.assertEqual(st.due_now, 0)
        self.assertEqual(st.due_date, today + timedelta(days=25))

    def test_duplicate_active_enrolment_blocked(self):
        s = self.student()
        services.enroll(s, self.dm, self.owner)
        with self.assertRaises(ValidationError):
            services.enroll(s, self.dm, self.owner)

    def test_enroll_closes_matching_lead(self):
        lead, _ = services.create_lead("Ram Shrestha", "9841234567", self.owner, course=self.dm)
        s, _ = services.upsert_student("Ram Shrestha", "9841234567", self.owner)
        services.enroll(s, self.dm, self.owner)
        lead.refresh_from_db()
        self.assertEqual(lead.status, "ENROLLED")


@override_settings(REMINDER_OFFSETS=[-3, 0, 3, 7], REMINDER_MIN_GAP_DAYS=2)
class ReminderTests(Base):
    def test_schedule_and_dedupe(self):
        today = date.today()
        e = self.enrol(due=today + timedelta(days=3))
        key, amount, due = whatsapp.reminder_plan(e, today)
        self.assertEqual(amount, Decimal("20000"))
        entry = whatsapp.send_fee_reminder(e, dedupe_key=key, amount=amount, due_date=due)
        self.assertEqual(entry.status, MessageLog.Status.SIMULATED)  # WhatsApp not configured in tests
        self.assertIsNone(whatsapp.reminder_plan(e, today))  # no repeat
        self.assertIsNone(whatsapp.reminder_plan(e, today + timedelta(days=1)))  # min gap
        self.assertIsNotNone(whatsapp.reminder_plan(e, today + timedelta(days=3)))  # due day stage

    def test_nothing_before_first_stage(self):
        e = self.enrol(due=date.today() + timedelta(days=10))
        self.assertIsNone(whatsapp.reminder_plan(e))

    def test_opt_out_is_respected(self):
        s = self.student()
        s.whatsapp_opt_out = True
        s.save()
        e = self.enrol(student=s, due=date.today())
        self.assertEqual(whatsapp.send_fee_reminder(e).status, MessageLog.Status.SKIPPED)

    def test_paid_enrolment_skipped(self):
        e = self.enrol(fee="500", due=date.today())
        services.record_payment(e, "500", "CASH", self.owner)
        self.assertIsNone(whatsapp.reminder_plan(e))

    def test_run_automatic_reminders(self):
        self.enrol(due=date.today() - timedelta(days=1))
        res = whatsapp.run_automatic_reminders(dry_run=True)
        self.assertEqual(len(res), 1)
        res = whatsapp.run_automatic_reminders()
        self.assertEqual(res[0][3], "Simulated (WhatsApp not configured)")
        self.assertEqual(whatsapp.run_automatic_reminders(), [])

    def test_stop_reply_opts_out(self):
        s = self.student()
        whatsapp.handle_webhook({"entry": [{"changes": [{"value": {"messages": [
            {"from": "9779841234567", "text": {"body": "STOP"}}]}}]}]})
        s.refresh_from_db()
        self.assertTrue(s.whatsapp_opt_out)

    def test_delivery_status_update(self):
        e = self.enrol()
        m = MessageLog.objects.create(student=e.student, enrollment=e, provider_id="wamid.X", status="SENT")
        whatsapp.handle_webhook({"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.X", "status": "delivered"}]}}]}]})
        m.refresh_from_db()
        self.assertEqual(m.status, "DELIVERED")
        whatsapp.handle_webhook({"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.X", "status": "sent"}]}}]}]})
        m.refresh_from_db()
        self.assertEqual(m.status, "DELIVERED")  # never goes backwards


class PermissionTests(Base):
    def test_role_access(self):
        e = self.enrol()
        cases = [
            (self.counsellor, "crm:lead_list", 200), (self.counsellor, "crm:finance", 403),
            (self.counsellor, "crm:audit_list", 403), (self.counsellor, "crm:pending_fees", 200),
            (self.accountant, "crm:lead_list", 403), (self.accountant, "crm:finance", 200),
            (self.accountant, "crm:audit_list", 403), (self.owner, "crm:audit_list", 200),
            (self.owner, "crm:finance", 200), (self.owner, "crm:dashboard", 200),
            (self.accountant, "crm:dashboard", 200), (self.counsellor, "crm:dashboard", 200),
        ]
        for user, name, code in cases:
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse(name)).status_code, code, (user.role, name))
        self.client.force_login(self.counsellor)  # counsellor must not record payments or send reminders
        self.assertEqual(self.client.get(reverse("crm:payment_new", args=[e.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("crm:enrollment_remind", args=[e.pk])).status_code, 403)

    def test_anonymous_redirected(self):
        r = self.client.get(reverse("crm:dashboard"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/accounts/login/", r["Location"])

    def test_all_pages_render_for_owner(self):
        e = self.enrol()
        p = services.record_payment(e, "1000", "CASH", self.owner)
        lead, _ = services.create_lead("Hari", "9812345670", self.owner, course=self.dm)
        services.create_installment_plan(e, 2, date.today(), 30)
        self.client.force_login(self.owner)
        names = [("crm:lead_list", []), ("crm:lead_new", []), ("crm:lead_detail", [lead.pk]), ("crm:lead_edit", [lead.pk]),
                 ("crm:student_list", []), ("crm:student_new", []), ("crm:student_detail", [e.student.pk]),
                 ("crm:student_edit", [e.student.pk]), ("crm:enrollment_new", [self.student("Z", "9811111111").pk]),
                 ("crm:enrollment_detail", [e.pk]), ("crm:enrollment_edit", [e.pk]), ("crm:installment_plan", [e.pk]),
                 ("crm:payment_new", [e.pk]), ("crm:receipt", [p.pk]), ("crm:payment_void", [p.pk]),
                 ("crm:pending_fees", []), ("crm:message_list", []), ("crm:finance", []), ("crm:expense_new", []),
                 ("crm:audit_list", []), ("crm:voice", []), ("crm:export_payments", []), ("crm:export_pending", []),
                 ("crm:export_expenses", [])]
        for n, args in names:
            r = self.client.get(reverse(n, args=args))
            self.assertEqual(r.status_code, 200, n)

    def test_http_flow_enrol_and_pay(self):
        self.client.force_login(self.owner)
        s = self.student()
        r = self.client.post(reverse("crm:enrollment_new", args=[s.pk]), {
            "course": self.dm.pk, "enrolled_on": date.today().isoformat(), "total_fee": "20000",
            "discount": "1000", "status": "ACTIVE"})
        self.assertEqual(r.status_code, 302)
        e = Enrollment.objects.get()
        r = self.client.post(reverse("crm:payment_new", args=[e.pk]), {
            "amount": "5000", "date": date.today().isoformat(), "method": "ESEWA"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(e.balance, Decimal("14000"))
        r = self.client.post(reverse("crm:payment_new", args=[e.pk]), {
            "amount": "99999", "date": date.today().isoformat(), "method": "CASH"})
        self.assertEqual(r.status_code, 200)  # form error, nothing saved
        self.assertEqual(Payment.objects.count(), 1)


class AuditTests(Base):
    def test_changes_logged_without_values(self):
        self.client.force_login(self.owner)
        s = self.student()
        self.client.get(reverse("crm:student_detail", args=[s.pk]))
        s.id_number = "SECRET-ID-999"
        s.save()
        logs = AuditLog.objects.all()
        self.assertTrue(logs.filter(action="VIEW", model="Student").exists())
        upd = logs.filter(action="UPDATE", model="Student").first()
        self.assertIn("id_number", upd.detail)
        for entry in logs:
            self.assertNotIn("SECRET-ID-999", entry.detail + entry.object_repr)
            self.assertNotIn("9841234567", entry.detail + entry.object_repr)


class VoiceParseTests(Base):
    def p(self, text):
        return voice.rules_parse(text)

    def test_enrol(self):
        r = self.p("add Ram Shrestha as new enrollment in digital marketing course")
        self.assertEqual(r["action"], "enroll_student")
        self.assertEqual(r["params"]["name"], "Ram Shrestha")
        self.assertEqual(r["params"]["course"], "digital marketing")
        r = self.p("Enroll Sita Rai 9841234567 in Python with fee 25,000 discount 2000")
        self.assertEqual(r["params"]["name"], "Sita Rai")
        self.assertEqual(r["params"]["phone"], "9779841234567")
        self.assertEqual((r["params"]["total_fee"], r["params"]["discount"]), ("25000", "2000"))

    def test_lead(self):
        r = self.p("add new lead Hari Thapa 9812345678 for Python from facebook")
        self.assertEqual(r["action"], "add_lead")
        self.assertEqual((r["params"]["name"], r["params"]["course"], r["params"]["source"]),
                         ("Hari Thapa", "Python", "FACEBOOK"))
        r = self.p("add Hari Thapa as a lead for graphic design")
        self.assertEqual((r["params"]["name"], r["params"]["course"]), ("Hari Thapa", "graphic design"))

    def test_payment_reminder_dues(self):
        r = self.p("record payment of 5000 from Ram Shrestha by esewa")
        self.assertEqual(r["action"], "record_payment")
        self.assertEqual((r["params"]["student"], r["params"]["amount"], r["params"]["method"]),
                         ("Ram Shrestha", "5000", "esewa"))
        r = self.p("Ram Shrestha paid 2,500 rupees")
        self.assertEqual((r["params"]["student"], r["params"]["amount"]), ("Ram Shrestha", "2500"))
        r = self.p("send reminder to Ram Shrestha")
        self.assertEqual((r["action"], r["params"]["student"]), ("send_reminder", "Ram Shrestha"))
        r = self.p("how much fee is pending for Ram Shrestha")
        self.assertEqual((r["action"], r["params"]["student"]), ("lookup_dues", "Ram Shrestha"))
        self.assertEqual(self.p("what is the weather")["action"], "unknown")


class VoiceFlowTests(Base):
    def call(self, user, text):
        self.client.force_login(user)
        r = self.client.post(reverse("crm:voice_parse"), json.dumps({"transcript": text}), content_type="application/json")
        return r.json()

    def confirm(self, d, params=None):
        params = params if params is not None else {f["key"]: f["value"] for f in d["preview"]["fields"]}
        return self.client.post(reverse("crm:voice_confirm"), json.dumps({"id": d["id"], "params": params}),
                               content_type="application/json")

    def test_enrol_by_voice_end_to_end(self):
        d = self.call(self.owner, "add Ram Shrestha 9841234567 as new enrollment in digital marketing course")
        self.assertTrue(d["preview"]["ok"], d)
        self.assertEqual(Student.objects.count(), 0)  # nothing written before confirmation
        r = self.confirm(d)
        self.assertEqual(r.status_code, 200, r.content)
        e = Enrollment.objects.get()
        self.assertEqual((e.student.full_name, e.course, e.total_fee), ("Ram Shrestha", self.dm, Decimal("20000.00")))
        self.assertEqual(self.confirm(d).status_code, 404)  # cannot replay a command

    def test_missing_phone_can_be_fixed_in_confirmation(self):
        d = self.call(self.owner, "add Sita Rai as new enrollment in python")
        self.assertFalse(d["preview"]["ok"])
        self.assertTrue(any("Phone" in e for e in d["preview"]["errors"]))
        params = {f["key"]: f["value"] for f in d["preview"]["fields"]}
        params["phone"] = "9812345678"
        self.assertEqual(self.confirm(d, params).status_code, 200)
        self.assertEqual(Enrollment.objects.get().course, self.py)

    def test_payment_and_reminder_and_lookup(self):
        e = self.enrol()
        d = self.call(self.accountant, "record payment of 5000 from Ram Shrestha by khalti")
        self.assertEqual(self.confirm(d).status_code, 200)
        pay = Payment.objects.get()
        self.assertEqual((pay.amount, pay.method), (Decimal("5000"), "KHALTI"))
        d = self.call(self.accountant, "send reminder to Ram Shrestha")
        self.assertEqual(self.confirm(d).status_code, 200)
        self.assertEqual(MessageLog.objects.count(), 1)
        d = self.call(self.accountant, "how much is pending for Ram Shrestha")
        self.assertTrue(d["executed"])
        self.assertIn("15,000.00", d["message"])

    def test_overpayment_blocked(self):
        self.enrol(fee="1000")
        d = self.call(self.owner, "record payment of 5000 from Ram Shrestha")
        self.assertFalse(d["preview"]["ok"])
        self.assertEqual(self.confirm(d).status_code, 400)
        self.assertEqual(Payment.objects.count(), 0)

    def test_role_limits_voice(self):
        d = self.call(self.counsellor, "record payment of 100 from Ram Shrestha")
        self.assertIn("role is not allowed", " ".join(d["preview"]["errors"]))
        d = self.call(self.accountant, "add new lead Hari 9812345678")
        self.assertIn("role is not allowed", " ".join(d["preview"]["errors"]))
        self.assertEqual(Lead.objects.count(), 0)

    def test_another_user_cannot_confirm(self):
        d = self.call(self.owner, "add Ram Shrestha 9841234567 as new enrollment in python")
        self.client.force_login(self.counsellor)
        r = self.client.post(reverse("crm:voice_confirm"), json.dumps({"id": d["id"], "params": {}}), content_type="application/json")
        self.assertEqual(r.status_code, 404)

    def test_ambiguous_student_needs_phone(self):
        self.enrol(self.student("Ram Shrestha", "9841234567"))
        self.enrol(self.student("Ram Karki", "9851234567"))
        d = self.call(self.owner, "record payment of 100 from Ram")
        self.assertIn("Several students", " ".join(d["preview"]["errors"]))

    def test_fuzzy_course(self):
        self.assertEqual(services.resolve_course("digital marketting"), self.dm)
        self.assertEqual(services.resolve_course("python"), self.py)
        self.assertIsNone(services.resolve_course("cooking"))


class ApiTests(Base):
    @override_settings(LEAD_API_KEY="k" * 24)
    def test_lead_api(self):
        url = reverse("crm:api_lead")
        body = json.dumps({"name": "Gita", "phone": "9801112233", "course": "python", "source": "website", "message": "Call me"})
        self.assertEqual(self.client.post(url, body, content_type="application/json").status_code, 401)
        self.assertEqual(self.client.post(url, body, content_type="application/json", headers={"X-API-Key": "bad"}).status_code, 401)
        r = self.client.post(url, body, content_type="application/json", headers={"X-API-Key": "k" * 24})
        self.assertEqual(r.status_code, 201)
        r = self.client.post(url, body, content_type="application/json", headers={"X-API-Key": "k" * 24})
        self.assertEqual((r.status_code, r.json()["created"]), (200, False))  # de-duplicated by phone
        lead = Lead.objects.get()
        self.assertEqual((lead.course_interest, lead.source, lead.notes), (self.py, "WEBSITE", "Call me"))
        bad = self.client.post(url, json.dumps({"name": "x", "phone": "12"}), content_type="application/json", headers={"X-API-Key": "k" * 24})
        self.assertEqual(bad.status_code, 400)

    def test_lead_api_disabled_without_key(self):
        self.assertEqual(self.client.post(reverse("crm:api_lead"), "{}", content_type="application/json").status_code, 503)

    @override_settings(WHATSAPP_APP_SECRET="s3cret", WHATSAPP_VERIFY_TOKEN="vtok")
    def test_webhook_security(self):
        url = reverse("crm:whatsapp_webhook")
        self.assertEqual(self.client.get(url, {"hub.mode": "subscribe", "hub.verify_token": "vtok", "hub.challenge": "123"}).content, b"123")
        self.assertEqual(self.client.get(url, {"hub.mode": "subscribe", "hub.verify_token": "no", "hub.challenge": "123"}).status_code, 403)
        body = json.dumps({"entry": []}).encode()
        self.assertEqual(self.client.post(url, body, content_type="application/json").status_code, 403)
        sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
        self.assertEqual(self.client.post(url, body, content_type="application/json", headers={"X-Hub-Signature-256": sig}).status_code, 200)


class AuthTests(Base):
    def test_2fa_login_flow(self):
        secret = pyotp.random_base32()
        self.owner.otp_secret, self.owner.otp_enabled = secret, True
        self.owner.save()
        r = self.client.post(reverse("accounts:login"), {"username": "owner", "password": "Str0ng-pass-123"})
        self.assertRedirects(r, reverse("accounts:verify_2fa"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("crm:dashboard")).status_code, 302)  # not logged in yet
        r = self.client.post(reverse("accounts:verify_2fa"), {"code": "000000"})
        self.assertEqual(r.status_code, 200)
        r = self.client.post(reverse("accounts:verify_2fa"), {"code": pyotp.TOTP(secret).now()})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.client.get(reverse("crm:dashboard")).status_code, 200)

    def test_secret_encrypted_at_rest(self):
        self.owner.otp_secret = "JBSWY3DPEHPK3PXP"
        self.owner.save()
        with connection.cursor() as c:
            c.execute("select otp_secret from accounts_user where id=%s", [self.owner.pk])
            self.assertTrue(c.fetchone()[0].startswith("enc1:"))

    @override_settings(REQUIRE_2FA=True)
    def test_2fa_enforced(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("crm:dashboard"))
        self.assertRedirects(r, reverse("accounts:setup_2fa"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("accounts:setup_2fa")).status_code, 200)

    def test_admin_login_goes_through_our_login(self):
        from django.conf import settings
        r = self.client.get("/" + settings.ADMIN_URL + "login/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/accounts/login/", r["Location"])

    def test_logout_requires_post(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("accounts:logout")).status_code, 405)
        self.assertEqual(self.client.post(reverse("accounts:logout")).status_code, 302)


class CsvTests(Base):
    def test_formula_injection_neutralised(self):
        from crm.views import csv_safe
        self.assertEqual(csv_safe("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(csv_safe("Ram"), "Ram")
