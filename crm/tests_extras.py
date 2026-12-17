import tempfile
from datetime import date, timedelta
from pathlib import Path

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from . import services
from .billing import build_bill
from .models import Attendance, Certificate, Course
from .templatetags.bs_tags import bs

PLAIN = {"SECURE_SSL_REDIRECT": False, "REQUIRE_2FA": False}


@override_settings(**PLAIN)
class ExtrasTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("boss", "b@x.com", "Str0ng-pass-123!")
        self.client.force_login(self.user)
        self.course = Course.objects.create(name="Python", default_fee=10000)
        self.student = services.upsert_student("Test Student", "9800000001", self.user)[0]
        self.e = services.enroll(self.student, self.course, self.user, due_date=date.today() - timedelta(days=2))

    def test_bs(self):
        self.assertEqual(bs(date(2026, 4, 14)), "1 Baisakh 2083")

    def test_pages(self):
        for name in ("fees_today", "attendance", "certificate_list", "conversion"):
            self.assertEqual(self.client.get(reverse(f"crm:{name}")).status_code, 200, name)
        self.assertContains(self.client.get(reverse("crm:fees_today")), "Test Student")
        p = services.record_payment(self.e, 500, "CASH", self.user)
        self.assertContains(self.client.get(reverse("crm:receipt", args=[p.pk])), " BS")
        self.assertTrue(build_bill(self.student, [self.e], "B-1").startswith(b"%PDF"))

    def test_attendance(self):
        data = {"course": self.course.pk, "date": date.today().isoformat(), "shown": [self.e.pk], "present": [self.e.pk]}
        self.client.post(reverse("crm:attendance"), data)
        self.client.post(reverse("crm:attendance"), data)
        self.assertEqual(Attendance.objects.filter(present=True).count(), 1)
        self.assertContains(self.client.get(reverse("crm:attendance"), {"course": self.course.pk}), "100%")

    def test_certificate(self):
        self.client.post(reverse("crm:certificate_issue", args=[self.e.pk]))
        self.client.post(reverse("crm:certificate_issue", args=[self.e.pk]))
        cert = Certificate.objects.get()
        res = self.client.get(reverse("crm:certificate_pdf", args=[cert.pk]))
        self.assertTrue(res.content.startswith(b"%PDF"))
        self.assertContains(self.client.get(reverse("crm:certificate_list")), cert.number)


class BackupTests(TransactionTestCase):
    def test_backup_copy_and_restore(self):
        with tempfile.TemporaryDirectory() as d:
            with override_settings(BACKUP_DIR=Path(d, "a"), BACKUP_COPY_DIR=str(Path(d, "b")),
                                   BACKUP_RCLONE_REMOTE="", BACKUP_ENCRYPTION_KEY=Fernet.generate_key().decode()):
                call_command("backup_db", verbosity=0)
                call_command("test_restore", verbosity=0)
                copy = next(Path(d, "b").iterdir())
                copy.write_bytes(b"broken")
                with self.assertRaises(CommandError):
                    call_command("test_restore", str(copy))
