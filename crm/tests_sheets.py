import json
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, unquote, urlparse

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from crm import messaging, services, whatsapp
from crm.models import Course, Enrollment, Lead, LeadSheet, MessageLog, MessageTemplate, Student

User = get_user_model()


def mk(name, role):
    return User.objects.create_user(name, password="Str0ng-pass-123", role=role)


class Base(TestCase):
    def setUp(self):
        self.owner, self.couns, self.acct = mk("own", "OWNER"), mk("cou", "COUNSELLOR"), mk("acc", "ACCOUNTANT")
        self.py = Course.objects.create(name="Python Programming", default_fee=Decimal("2000"))
        self.dm = Course.objects.create(name="Digital Marketing with AI", default_fee=Decimal("12999"))
        self.sheet = LeadSheet.objects.create(name="Python", course=self.py)
        self.tpl = MessageTemplate.objects.create(name="Follow", kind="FOLLOWUP", body="Namaste {name}, about {course} at {institute}. {foo}")

    def post_json(self, url, data):
        return self.client.post(url, json.dumps(data), content_type="application/json")

    def lead(self, name="Hari Thapa", phone="9812345678", **kw):
        return Lead.objects.create(name=name, phone=phone, sheet=kw.pop("sheet", self.sheet), **kw)


class SheetTests(Base):
    def test_default_sheet_created_and_redirect(self):
        LeadSheet.objects.all().delete()
        self.client.force_login(self.couns)
        r = self.client.get(reverse("crm:sheet_index"))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(LeadSheet.objects.get().name, "General")

    def test_seed_defaults_creates_sheet_per_course_and_templates(self):
        call_command("seed_defaults", stdout=open("/dev/null", "w"))
        self.assertTrue(LeadSheet.objects.filter(name="n8n Automation", course__isnull=False).exists())
        self.assertEqual(MessageTemplate.objects.filter(kind="FEE").count(), 2)
        call_command("seed_defaults", stdout=open("/dev/null", "w"))       # idempotent
        self.assertEqual(Course.objects.filter(name="n8n Automation").count(), 1)

    def test_grid_page_renders_for_each_tab(self):
        self.lead()
        self.client.force_login(self.couns)
        for ref in (self.sheet.pk, "all", "unsorted"):
            r = self.client.get(reverse("crm:sheet_view", args=[ref]))
            self.assertEqual(r.status_code, 200, ref)
        r = self.client.get(reverse("crm:sheet_view", args=[self.sheet.pk]), {"q": "9812345678", "sort": "name", "status": "NEW", "due": "1"})
        self.assertEqual(r.status_code, 200)

    def test_accountant_cannot_see_or_edit_leads(self):
        l = self.lead()
        self.client.force_login(self.acct)
        self.assertEqual(self.client.get(reverse("crm:sheet_view", args=[self.sheet.pk])).status_code, 403)
        self.assertEqual(self.post_json(reverse("crm:sheet_cell"), {"id": l.pk, "field": "name", "value": "x"}).status_code, 403)

    def test_new_row_gets_sheet_course_automatically(self):
        self.client.force_login(self.couns)
        r = self.post_json(reverse("crm:sheet_row", args=[self.sheet.pk]), {"fields": {"name": "Gita Rai", "phone": "9801112233"}})
        self.assertEqual(r.status_code, 200)
        l = Lead.objects.get(name="Gita Rai")
        self.assertEqual((l.sheet, l.course_interest, l.phone, l.assigned_to), (self.sheet, self.py, "9779801112233", self.couns))
        self.assertIn('data-id="%d"' % l.pk, r.json()["html"])

    def test_new_row_needs_name_or_phone(self):
        self.client.force_login(self.couns)
        r = self.post_json(reverse("crm:sheet_row", args=[self.sheet.pk]), {"fields": {"notes": "just a note"}})
        self.assertEqual(r.status_code, 400)
        r = self.post_json(reverse("crm:sheet_row", args=[self.sheet.pk]), {"fields": {"phone": "123"}})
        self.assertEqual(r.status_code, 400)

    def test_cell_edits_and_validation(self):
        l = self.lead()
        self.client.force_login(self.couns)
        cell = lambda f, v: self.post_json(reverse("crm:sheet_cell"), {"id": l.pk, "field": f, "value": v})
        self.assertEqual(cell("name", "  Hari B  ").status_code, 200)
        self.assertEqual(cell("status", "COUNSELLED").status_code, 200)
        self.assertEqual(cell("status", "WON").status_code, 400)
        self.assertEqual(cell("source", "FACEBOOK").status_code, 200)
        self.assertEqual(cell("course_interest", str(self.dm.pk)).status_code, 200)
        self.assertEqual(cell("course_interest", "9999").status_code, 400)
        self.assertEqual(cell("next_followup", "2026-12-01").status_code, 200)
        self.assertEqual(cell("next_followup", "tomorrow").status_code, 400)
        self.assertEqual(cell("notes", "wants evening batch").status_code, 200)
        self.assertEqual(cell("phone", "abc").status_code, 400)
        r = cell("phone", "+977 9801234567")
        self.assertEqual(r.json()["value"], "9779801234567")
        self.assertEqual(cell("phone_idx", "x").status_code, 400)            # non-editable columns refused
        self.assertEqual(cell("created_by", "1").status_code, 400)
        l.refresh_from_db()
        self.assertEqual((l.name, l.status, l.source, l.course_interest, l.next_followup, l.notes),
                         ("Hari B", "COUNSELLED", "FACEBOOK", self.dm, date(2026, 12, 1), "wants evening batch"))

    def test_duplicate_phone_warning(self):
        a, b = self.lead(), self.lead("Other", "9801112233")
        self.client.force_login(self.couns)
        r = self.post_json(reverse("crm:sheet_cell"), {"id": b.pk, "field": "phone", "value": "9812345678"})
        self.assertIn("warning", r.json())

    def test_paste_default_columns_header_and_dedupe(self):
        self.client.force_login(self.couns)
        url = reverse("crm:sheet_paste", args=[self.sheet.pk])
        text = "Sita Rai\t9811111111\tdigital marketing\tfacebook\tcall after 5\nRam K\t98-2222-2222\t\tinstagram\t\nNoPhone\tabc\t\t\t"
        r = self.post_json(url, {"text": text}).json()
        self.assertEqual(r["created"], 3)
        sita = Lead.objects.get(name="Sita Rai")
        self.assertEqual((sita.course_interest, sita.source, sita.notes), (self.dm, "FACEBOOK", "call after 5"))
        self.assertEqual(Lead.objects.get(name="Ram K").course_interest, self.py)       # sheet's course
        self.assertIn("Original phone: abc", Lead.objects.get(name="NoPhone").notes)
        r = self.post_json(url, {"text": "Contact\tName\tCourse\n9811111111\tSita again\tpython\n9833333333\tNew One\tpython"}).json()
        self.assertEqual((r["created"], r["skipped_count"]), (1, 1))                   # header order + duplicate phone skipped
        self.assertEqual(Lead.objects.get(name="New One").phone, "9779833333333")
        self.assertEqual(self.post_json(url, {"text": ""}).status_code, 400)

    def test_bulk_move_and_status_and_sheet_delete(self):
        a, b = self.lead(), self.lead("B", "9801112233")
        other = LeadSheet.objects.create(name="DM", course=self.dm)
        self.client.force_login(self.couns)
        r = self.post_json(reverse("crm:sheet_bulk"), {"ids": [a.pk, b.pk], "action": "move", "value": str(other.pk)})
        self.assertEqual(r.json()["count"], 2)
        self.assertEqual(Lead.objects.filter(sheet=other).count(), 2)
        self.post_json(reverse("crm:sheet_bulk"), {"ids": [a.pk], "action": "status", "value": "LOST"})
        a.refresh_from_db()
        self.assertEqual(a.status, "LOST")
        self.assertEqual(self.post_json(reverse("crm:sheet_bulk"), {"ids": [a.pk], "action": "status", "value": "BAD"}).status_code, 400)
        self.assertEqual(self.post_json(reverse("crm:sheet_bulk"), {"ids": [], "action": "move", "value": "1"}).status_code, 400)
        self.client.post(reverse("crm:sheet_delete", args=[other.pk]))
        self.assertEqual(Lead.objects.count(), 2)                       # leads are never lost with their sheet
        self.assertEqual(Lead.objects.filter(sheet__isnull=True).count(), 2)

    def test_sheet_create_and_edit(self):
        self.client.force_login(self.couns)
        r = self.client.post(reverse("crm:sheet_new"), {"name": "Flutter", "course": self.dm.pk})
        self.assertEqual(r.status_code, 302)
        s = LeadSheet.objects.get(name="Flutter")
        self.assertEqual(self.client.get(reverse("crm:sheet_rename", args=[s.pk])).status_code, 200)
        self.assertEqual(self.client.post(reverse("crm:sheet_new"), {"name": "Flutter"}).status_code, 200)   # unique names

    def test_names_are_escaped_in_grid(self):
        self.client.force_login(self.couns)
        r = self.post_json(reverse("crm:sheet_row", args=[self.sheet.pk]), {"fields": {"name": '"><script>alert(1)</script>'}})
        self.assertNotIn("<script>", r.json()["html"])
        page = self.client.get(reverse("crm:sheet_view", args=[self.sheet.pk])).content.decode()
        self.assertNotIn("<script>alert(1)", page)

    def test_phone_is_encrypted_at_rest_for_sheet_rows(self):
        from django.db import connection
        self.lead()
        with connection.cursor() as c:
            c.execute("select phone, notes from crm_lead")
            for v in c.fetchone():
                self.assertTrue(not v or v.startswith("enc1:"))


class MessagingUnitTests(Base):
    def test_render_and_link(self):
        self.assertEqual(messaging.render("Hi {name} {x} {course}", {"name": "Ram", "course": "Py"}), "Hi Ram {x} Py")
        link = messaging.wa_link("9812345678", "Namaste Ram & Sita! 100%")
        u = urlparse(link)
        self.assertEqual((u.netloc, u.path), ("wa.me", "/9779812345678"))
        self.assertEqual(parse_qs(u.query)["text"][0], "Namaste Ram & Sita! 100%")

    def test_recipient_flags(self):
        ok = messaging._lead_rec(self.lead(), self.owner)
        none = messaging._lead_rec(self.lead("NoPhone", ""), self.owner)
        out = messaging._lead_rec(self.lead("Out", "9801112233", whatsapp_opt_out=True), self.owner)
        self.assertEqual((ok.ok, none.reason, out.reason), (True, "No valid phone number", "Opted out of WhatsApp"))
        self.assertEqual(ok.vars["course"], "our courses")


class WhatsAppActionTests(Base):
    def test_open_lead_chat_logs_and_marks_contacted(self):
        l = self.lead(course_interest=self.py)
        self.client.force_login(self.couns)
        r = self.client.get(reverse("crm:wa_open", args=["lead", l.pk]), {"t": self.tpl.pk})
        self.assertEqual(r.status_code, 302)
        u = urlparse(r["Location"])
        self.assertEqual(u.netloc, "wa.me")
        self.assertEqual(parse_qs(u.query)["text"][0], "Namaste Hari, about Python Programming at IT Skills Training Nepal. {foo}")
        l.refresh_from_db()
        self.assertEqual((l.status, bool(l.last_contacted)), ("CONTACTED", True))
        log = MessageLog.objects.get()
        self.assertEqual((log.status, log.kind, log.lead, log.sent_by), ("OPENED", "FOLLOWUP", l, self.couns))
        self.assertNotIn("9812345678", log.to_phone_masked)

    def test_cannot_open_chat_without_phone_or_when_opted_out_or_wrong_role(self):
        nophone, optout, fine = self.lead("A", ""), self.lead("B", "9801112233", whatsapp_opt_out=True), self.lead("C", "9822222222")
        self.client.force_login(self.couns)
        for l in (nophone, optout):
            r = self.client.get(reverse("crm:wa_open", args=["lead", l.pk]))
            self.assertEqual(r.status_code, 302)
            self.assertNotIn("wa.me", r["Location"])
        self.assertEqual(MessageLog.objects.count(), 0)
        self.client.force_login(self.acct)
        self.assertEqual(self.client.get(reverse("crm:wa_open", args=["lead", fine.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("crm:wa_open", args=["bogus", fine.pk])).status_code, 404)

    def test_buttons_show_on_detail_pages(self):
        l = self.lead()
        s = Student.objects.create(full_name="Stu Dent", phone="9855555555")
        self.client.force_login(self.couns)
        self.assertContains(self.client.get(reverse("crm:lead_detail", args=[l.pk])), reverse("crm:wa_open", args=["lead", l.pk]))
        self.assertContains(self.client.get(reverse("crm:student_detail", args=[s.pk])), reverse("crm:wa_open", args=["student", s.pk]))


class BulkTests(Base):
    def setUp(self):
        super().setUp()
        self.a = self.lead("Ram Shrestha", "9811111111", course_interest=self.py)
        self.b = self.lead("Sita Rai", "9822222222", course_interest=self.dm)
        self.no = self.lead("No Phone", "")
        self.out = self.lead("Opted Out", "9833333333", whatsapp_opt_out=True)
        self.client.force_login(self.couns)

    def test_compose_lists_people_and_flags_unreachable(self):
        r = self.client.get(reverse("crm:message_compose"), {"audience": "leads", "sheet": self.sheet.pk})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context["recipients"]), 4)
        self.assertEqual(r.context["ok_count"], 2)
        r = self.client.post(reverse("crm:message_compose"), {"audience": "leads", "ids": f"{self.a.pk},{self.b.pk}"})
        self.assertEqual([x.name for x in r.context["recipients"]], ["Sita Rai", "Ram Shrestha"])

    def test_default_wording_and_template_list_match_the_audience(self):
        MessageTemplate.objects.create(name="Fee reminder", kind="FEE", body="Rs. {amount} due {due_date}")
        MessageTemplate.objects.create(name="Open day", kind="GENERAL", body="Open day at {institute}")
        r = self.client.get(reverse("crm:message_compose"), {"audience": "leads"})
        self.assertEqual(r.context["default_body"], self.tpl.body)                       # follow-up wording first
        self.assertNotIn("FEE", {t.kind for t in r.context["templates"]})
        self.client.force_login(self.acct)
        r = self.client.get(reverse("crm:message_compose"), {"audience": "fees"})
        self.assertEqual({t.kind for t in r.context["templates"]}, {"FEE"})
        self.assertEqual(r.context["default_body"], "Rs. {amount} due {due_date}")

    def test_queue_send_personalises_each_message(self):
        keys = [f"lead:{x.pk}" for x in (self.a, self.b, self.no, self.out)]
        r = self.client.post(reverse("crm:message_send"), {"recipients": keys, "mode": "queue",
                                                           "body": "Namaste {name}, {course} batch starts soon."})
        self.assertEqual(r.status_code, 302)
        logs = MessageLog.objects.order_by("id")
        self.assertEqual(logs.count(), 2)                                # no-phone and opted-out left out
        self.assertEqual({l.status for l in logs}, {"QUEUED"})
        self.assertEqual(sorted(l.body_preview for l in logs),
                         ["Namaste Ram, Python Programming batch starts soon.", "Namaste Sita, Digital Marketing with AI batch starts soon."])
        cid = logs[0].campaign
        self.assertTrue(cid and all(l.campaign == cid for l in logs))
        page = self.client.get(r["Location"])
        self.assertContains(page, "Open WhatsApp")

    def test_queue_open_and_skip(self):
        self.client.post(reverse("crm:message_send"), {"recipients": [f"lead:{self.a.pk}", f"lead:{self.b.pk}"], "mode": "queue", "body": "Hi {name}"})
        first, second = MessageLog.objects.order_by("id")
        r = self.client.get(reverse("crm:wa_log_open", args=[first.pk]))
        self.assertEqual(urlparse(r["Location"]).netloc, "wa.me")
        self.assertEqual(unquote(urlparse(r["Location"]).query), "text=" + first.body_preview)
        first.refresh_from_db()
        lead = Lead.objects.get(pk=first.lead_id)
        self.assertEqual((first.status, lead.status, bool(lead.last_contacted)), ("OPENED", "CONTACTED", True))
        self.client.post(reverse("crm:wa_log_skip", args=[second.pk]))
        second.refresh_from_db()
        self.assertEqual(second.status, "SKIPPED")
        r = self.client.get(reverse("crm:wa_log_open", args=[second.pk]))          # skipped ones cannot be opened
        self.assertNotIn("wa.me", r["Location"])

    def test_send_requires_message_and_recipients(self):
        r = self.client.post(reverse("crm:message_send"), {"recipients": [f"lead:{self.a.pk}"], "mode": "queue", "body": " "})
        self.assertEqual(MessageLog.objects.count(), 0)
        r = self.client.post(reverse("crm:message_send"), {"recipients": [], "mode": "queue", "body": "Hi"})
        self.assertEqual(MessageLog.objects.count(), 0)

    def test_recipient_keys_are_rechecked_against_role(self):
        self.client.force_login(self.acct)                         # accountants may not message leads
        self.client.post(reverse("crm:message_send"), {"recipients": [f"lead:{self.a.pk}"], "mode": "queue", "body": "Hi {name}"})
        self.assertEqual(MessageLog.objects.count(), 0)
        self.client.force_login(self.couns)                        # counsellors may not message fee audiences
        e = Enrollment.objects.create(student=Student.objects.create(full_name="F", phone="9844444444"), course=self.py,
                                      total_fee=Decimal("2000"), due_date=date.today())
        self.client.post(reverse("crm:message_send"), {"recipients": [f"enrollment:{e.pk}"], "mode": "queue", "body": "Hi {name}"})
        self.assertEqual(MessageLog.objects.count(), 0)

    def test_phone_numbers_from_the_browser_are_ignored(self):
        self.client.post(reverse("crm:message_send"), {"recipients": [f"lead:{self.a.pk}"], "phone": "9800000000", "mode": "queue", "body": "Hi"})
        log = MessageLog.objects.get()
        r = self.client.get(reverse("crm:wa_log_open", args=[log.pk]))
        self.assertIn("9779811111111", r["Location"])

    def test_api_mode_needs_an_approved_template_and_is_simulated_without_credentials(self):
        keys = [f"lead:{self.a.pk}"]
        self.client.post(reverse("crm:message_send"), {"recipients": keys, "mode": "api", "body": "x"})
        self.assertEqual(MessageLog.objects.count(), 0)
        t = MessageTemplate.objects.create(name="Promo", kind="GENERAL", body="Hi {name}, {course}", api_template="promo_v1", api_params="name,course")
        r = self.client.post(reverse("crm:message_send"), {"recipients": keys, "mode": "api", "api_template": t.pk, "body": "ignored"})
        log = MessageLog.objects.get()
        self.assertEqual((log.status, log.template, log.body_preview), ("SIMULATED", "promo_v1", "Hi Ram, Python Programming"))
        self.assertEqual(self.client.get(r["Location"]).status_code, 200)

    @override_settings(WHATSAPP_TOKEN="t", WHATSAPP_PHONE_NUMBER_ID="123")
    def test_api_mode_sends_template_with_ordered_params(self):
        from unittest import mock
        t = MessageTemplate.objects.create(name="Promo", kind="GENERAL", body="Hi {name}, {course}", api_template="promo_v1", api_params="course,name")
        resp = mock.Mock(ok=True, content=b"1")
        resp.json.return_value = {"messages": [{"id": "wamid.ABC"}]}
        with mock.patch("crm.whatsapp.requests.post", return_value=resp) as post:
            self.client.post(reverse("crm:message_send"), {"recipients": [f"lead:{self.a.pk}"], "mode": "api", "api_template": t.pk, "body": "x"})
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["to"], "9779811111111")
        self.assertEqual(payload["template"]["name"], "promo_v1")
        self.assertEqual([p["text"] for p in payload["template"]["components"][0]["parameters"]], ["Python Programming", "Ram"])
        self.assertEqual(MessageLog.objects.get().status, "SENT")
        self.assertEqual(MessageLog.objects.get().provider_id, "wamid.ABC")

    def test_student_and_fee_audiences(self):
        stu = Student.objects.create(full_name="Pay Later", phone="9855555555")
        e = Enrollment.objects.create(student=stu, course=self.py, total_fee=Decimal("2000"), due_date=date.today() - timedelta(days=3))
        self.client.force_login(self.acct)
        r = self.client.get(reverse("crm:message_compose"), {"audience": "fees", "overdue": "1"})
        recs = r.context["recipients"]
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].vars["amount"], "2,000")
        self.assertEqual(recs[0].vars["course"], "Python Programming")
        r = self.client.get(reverse("crm:message_compose"), {"audience": "students"})
        self.assertEqual(len(r.context["recipients"]), 1)
        self.client.post(reverse("crm:message_send"), {"recipients": [f"enrollment:{e.pk}"], "mode": "queue",
                                                       "body": "Namaste {name}, Rs. {amount} for {course} was due {due_date}."})
        self.assertIn("Rs. 2,000 for Python Programming", MessageLog.objects.get().body_preview)

    def test_stop_reply_opts_out_leads_too(self):
        whatsapp.handle_webhook({"entry": [{"changes": [{"value": {"messages": [{"from": "9779811111111", "text": {"body": "stop"}}]}}]}]})
        self.a.refresh_from_db()
        self.assertTrue(self.a.whatsapp_opt_out)


class TemplateAdminTests(Base):
    def test_template_pages(self):
        self.client.force_login(self.couns)
        self.assertEqual(self.client.get(reverse("crm:template_list")).status_code, 200)
        r = self.client.post(reverse("crm:template_new"), {"name": "Hello", "kind": "GENERAL", "body": "Hi {name}", "is_active": "on"})
        self.assertEqual(r.status_code, 302)
        t = MessageTemplate.objects.get(name="Hello")
        self.assertEqual(self.client.get(reverse("crm:template_edit", args=[t.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("crm:message_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("crm:message_compose")).status_code, 200)
