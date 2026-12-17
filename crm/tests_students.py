from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from crm import services
from crm.models import Batch, Course, Enrollment, Student

User = get_user_model()


class StudentMonthTabsTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("own", password="Str0ng-pass-123", role="OWNER")
        self.acct = User.objects.create_user("acc", password="Str0ng-pass-123", role="ACCOUNTANT")
        self.py = Course.objects.create(name="Python Programming")
        self.dm = Course.objects.create(name="Digital Marketing with AI")
        self.batch = Batch.objects.create(course=self.py, name="Eve", schedule="8-9 PM Online")

        def enrol(name, phone, course, day, fee, paid, status="ACTIVE", batch=None):
            s = Student.objects.filter(full_name=name).first() or Student.objects.create(full_name=name, phone=phone)
            e = Enrollment.objects.create(student=s, course=course, enrolled_on=day, total_fee=Decimal(fee), status=status, batch=batch)
            if paid:
                services.record_payment(e, paid, "CASH", self.owner)
            return e
        self.ram = enrol("Ram Shrestha", "9811111111", self.py, date(2026, 11, 3), "2000", "2000", batch=self.batch)
        self.sita = enrol("Sita Rai", "9822222222", self.dm, date(2026, 11, 10), "12999", "5000")
        self.gone = enrol("Left Early", "9833333333", self.py, date(2026, 11, 12), "2000", "500", status="DROPPED")
        self.hari = enrol("Hari Thapa", "9844444444", self.py, date(2026, 10, 5), "2000", "1000")
        self.ram_dm = enrol("Ram Shrestha", "9811111111", self.dm, date(2026, 10, 20), "12999", "12999")   # same person, earlier month
        enrol("Old Timer", "9855555555", self.py, date(2025, 12, 28), "2000", "2000")
        Student.objects.create(full_name="Never Enrolled", phone="9866666666")
        self.client.force_login(self.owner)

    def get(self, **params):
        return self.client.get(reverse("crm:student_list"), params)

    def names(self, r):
        return sorted(e.student.full_name for e in r.context["page"])

    def test_opens_on_newest_month_with_tabs_newest_first(self):
        r = self.get()
        self.assertEqual(r.status_code, 200)
        self.assertEqual([t["key"] for t in r.context["tabs"]], ["2026-11", "2026-10", "2025-12"])
        self.assertEqual([t["n"] for t in r.context["tabs"]], [3, 2, 1])
        self.assertEqual(r.context["month"], "2026-11")
        self.assertEqual(self.names(r), ["Left Early", "Ram Shrestha", "Sita Rai"])
        self.assertContains(r, "Nov 2026")
        self.assertContains(r, "Dec 2025")

    def test_each_month_shows_only_its_own_enrolments(self):
        self.assertEqual(self.names(self.get(month="2026-10")), ["Hari Thapa", "Ram Shrestha"])
        self.assertEqual(self.names(self.get(month="2025-12")), ["Old Timer"])
        nov = [e.course.name for e in self.get(month="2026-11").context["page"] if e.student.full_name == "Ram Shrestha"]
        octo = [e.course.name for e in self.get(month="2026-10").context["page"] if e.student.full_name == "Ram Shrestha"]
        self.assertEqual((nov, octo), (["Python Programming"], ["Digital Marketing with AI"]))   # one person, two months

    def test_month_summary_ignores_dropped_enrolments(self):
        r = self.get(month="2026-11")
        c = r.context
        self.assertEqual((c["n_students"], c["n_rows"], c["n_dropped"]), (3, 3, 1))
        self.assertEqual(c["sum_fee"], Decimal("14999.00"))        # 2000 + 12999, dropped one excluded
        self.assertEqual(c["sum_paid"], Decimal("7000.00"))
        self.assertEqual(c["sum_pending"], Decimal("7999.00"))
        self.assertContains(r, "8-9 PM Online")                      # class timing column

    def test_filters_inside_a_month(self):
        self.assertEqual(self.names(self.get(month="2026-11", q="sita")), ["Sita Rai"])
        self.assertEqual(self.names(self.get(month="2026-11", q="9811111111")), ["Ram Shrestha"])
        self.assertEqual(self.names(self.get(month="2026-11", q="digital")), ["Sita Rai"])        # by course text
        self.assertEqual(self.names(self.get(month="2026-11", course=self.py.pk)), ["Left Early", "Ram Shrestha"])
        self.assertEqual(self.names(self.get(month="2026-11", fee="pending")), ["Left Early", "Sita Rai"])
        self.assertEqual(self.names(self.get(month="2026-11", fee="paid")), ["Ram Shrestha"])
        self.assertEqual(self.names(self.get(month="2026-11", status="DROPPED")), ["Left Early"])
        self.assertEqual(self.names(self.get(month="2026-11", q="nobody")), [])

    def test_all_students_tab_and_bad_month_fall_back(self):
        r = self.get(month="all")
        self.assertEqual(r.context["mode"], "all")
        self.assertEqual(len(r.context["page"]), Student.objects.count())      # includes the never-enrolled student
        self.assertContains(r, "Never Enrolled")
        self.assertEqual(self.get(month="all", q="hari").context["page"].paginator.count, 1)
        for bad in ("2031-01", "garbage", "2026-13", "'; drop table"):
            self.assertEqual(self.get(month=bad).context["month"], "2026-11", bad)

    def test_no_enrolments_at_all_shows_all_students(self):
        Enrollment.objects.all().delete() if False else None
        from crm.models import Payment
        Payment.objects.all().delete()
        Enrollment.objects.all().delete()
        r = self.get()
        self.assertEqual((r.status_code, r.context["mode"]), (200, "all"))

    def test_accountant_sees_money_and_anonymous_is_sent_to_login(self):
        self.client.force_login(self.acct)
        r = self.get(month="2026-11")
        self.assertContains(r, "Pending")
        self.client.logout()
        self.assertEqual(self.get().status_code, 302)

    def test_big_month_is_paginated_and_does_not_query_per_row(self):
        for i in range(250):
            s = Student.objects.create(full_name=f"Bulk {i:03d}", phone=f"98{i:08d}"[:10])
            Enrollment.objects.create(student=s, course=self.py, enrolled_on=date(2026, 9, 1), total_fee=Decimal("2000"))
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as small:
            self.get(month="2026-11")
        with CaptureQueriesContext(connection) as big:
            r = self.get(month="2026-09")
        self.assertEqual(len(big), len(small))             # same number of queries for 3 rows or 250 rows
        self.assertEqual((r.context["page"].paginator.count, len(r.context["page"]), r.context["page"].paginator.num_pages), (250, 100, 3))
        r = self.get(month="2026-09", page=3)
        self.assertEqual(len(r.context["page"]), 50)
        self.assertContains(r, "Page 3 of 3")
        self.assertContains(r, "month=2026-09")        # pager keeps you on the same month
