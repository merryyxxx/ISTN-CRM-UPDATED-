from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from crm import messaging
from crm.models import AuditLog, Lead, LeadSheet, MessageLog, MessageTemplate, SenderNumber

User = get_user_model()


class SenderBase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("own", password="Str0ng-pass-123", role="OWNER")
        self.couns = User.objects.create_user("cou", password="Str0ng-pass-123", role="COUNSELLOR")
        self.s1, self.s2, self.s3 = SenderNumber.objects.order_by("position")
        self.tpl = MessageTemplate.objects.create(name="Hi", kind="FOLLOWUP", body="Namaste {name}")
        self.sheet = LeadSheet.objects.create(name="Py")
        self.lead = Lead.objects.create(name="Ram Shrestha", phone="9811111111", sheet=self.sheet)
        self.client.force_login(self.couns)

    def open_chat(self, **params):
        params.setdefault("t", self.tpl.pk)
        return self.client.get(reverse("crm:wa_open", args=["lead", self.lead.pk]), params)


class SeedTests(SenderBase):
    def test_the_three_institute_numbers_are_there(self):
        self.assertEqual([s.phone for s in (self.s1, self.s2, self.s3)], ["9779714382328", "9779807960480", "9779747726214"])
        self.assertEqual([s.phone_display for s in (self.s1, self.s2, self.s3)], ["9714382328", "9807960480", "9747726214"])
        self.assertTrue(all(s.is_active for s in (self.s1, self.s2, self.s3)))
        self.assertEqual(SenderNumber.objects.count(), 3)


class ChoosingTheNumberTests(SenderBase):
    def test_default_is_the_first_active_number(self):
        self.open_chat()
        self.assertEqual(MessageLog.objects.get().sender, self.s1)

    def test_explicit_choice_is_logged_and_remembered_for_the_session(self):
        self.open_chat(n=self.s2.pk)
        self.open_chat()                                    # no n: keeps the number chosen before
        self.assertEqual([l.sender for l in MessageLog.objects.order_by("id")], [self.s2, self.s2])
        self.open_chat(n=self.s3.pk)
        self.assertEqual(MessageLog.objects.order_by("-id").first().sender, self.s3)

    def test_bad_or_inactive_choices_fall_back_safely(self):
        self.s2.is_active = False
        self.s2.save()
        self.open_chat(n=self.s2.pk)
        self.assertEqual(MessageLog.objects.get().sender, self.s1)
        self.open_chat(n="999")
        self.open_chat(n="abc")
        self.assertEqual(set(MessageLog.objects.values_list("sender", flat=True)), {self.s1.pk})

    def test_link_style_follows_the_number(self):
        self.s2.link_style = "WEB"
        self.s2.save()
        auto = urlparse(self.open_chat(n=self.s1.pk)["Location"])
        web = urlparse(self.open_chat(n=self.s2.pk)["Location"])
        self.assertEqual((auto.netloc, auto.path), ("wa.me", "/9779811111111"))
        self.assertEqual(web.netloc, "web.whatsapp.com")
        q = parse_qs(web.query)
        self.assertEqual((q["phone"][0], q["text"][0]), ("9779811111111", "Namaste Ram"))

    def test_message_history_shows_the_number_used(self):
        self.open_chat(n=self.s3.pk)
        page = self.client.get(reverse("crm:message_list"))
        self.assertContains(page, "WhatsApp 3")


class BulkSenderTests(SenderBase):
    def test_compose_offers_the_numbers(self):
        r = self.client.get(reverse("crm:message_compose"), {"audience": "leads"})
        self.assertEqual([s.pk for s in r.context["senders"]], [self.s1.pk, self.s2.pk, self.s3.pk])
        for s in (self.s1, self.s2, self.s3):
            self.assertContains(r, s.phone_display)

    def test_queue_remembers_the_number_and_shows_it_on_top(self):
        r = self.client.post(reverse("crm:message_send"), {"recipients": [f"lead:{self.lead.pk}"], "mode": "queue",
                                                           "body": "Hi {name}", "sender": self.s3.pk})
        log = MessageLog.objects.get()
        self.assertEqual(log.sender, self.s3)
        page = self.client.get(r["Location"])
        self.assertContains(page, "Send these from WhatsApp 3")
        self.assertContains(page, "9747726214")

    def test_queue_uses_the_numbers_link_style(self):
        self.s2.link_style = "WEB"
        self.s2.save()
        self.client.post(reverse("crm:message_send"), {"recipients": [f"lead:{self.lead.pk}"], "mode": "queue",
                                                       "body": "Hi {name}", "sender": self.s2.pk})
        log = MessageLog.objects.get()
        r = self.client.get(reverse("crm:wa_log_open", args=[log.pk]))
        self.assertEqual(urlparse(r["Location"]).netloc, "web.whatsapp.com")

    def test_grid_and_buttons_have_a_from_picker(self):
        grid = self.client.get(reverse("crm:sheet_view", args=[self.sheet.pk]))
        self.assertContains(grid, 'id="wasender"')
        detail = self.client.get(reverse("crm:lead_detail", args=[self.lead.pk]))
        self.assertContains(detail, 'name="n"')
        self.assertContains(detail, "From WhatsApp 1")


class ManageNumbersTests(SenderBase):
    def test_only_the_owner_manages_numbers(self):
        self.assertEqual(self.client.get(reverse("crm:sender_list")).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("crm:sender_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("crm:sender_new")).status_code, 200)
        self.assertEqual(self.client.get(reverse("crm:sender_edit", args=[self.s1.pk])).status_code, 200)

    def test_add_edit_and_validation(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("crm:sender_new"), {"label": "Front desk", "phone": "98-0000-1111", "link_style": "WEB", "position": 5, "is_active": "on"})
        self.assertEqual(r.status_code, 302)
        new = SenderNumber.objects.get(label="Front desk")
        self.assertEqual((new.phone, new.link_style), ("9779800001111", "WEB"))
        bad = self.client.post(reverse("crm:sender_new"), {"label": "Bad", "phone": "123", "link_style": "AUTO", "position": 1})
        self.assertEqual(bad.status_code, 200)
        dup = self.client.post(reverse("crm:sender_new"), {"label": "Dup", "phone": "9714382328", "link_style": "AUTO", "position": 1})
        self.assertEqual(dup.status_code, 200)
        self.assertFalse(SenderNumber.objects.filter(label="Dup").exists())
        self.client.post(reverse("crm:sender_edit", args=[self.s1.pk]), {"label": "Admissions", "phone": "9714382328", "link_style": "AUTO", "position": 0, "is_active": "on"})
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.label, "Admissions")
        self.assertTrue(AuditLog.objects.filter(model="SenderNumber", action="UPDATE").exists())

    def test_with_no_active_numbers_everything_still_works(self):
        SenderNumber.objects.update(is_active=False)
        r = self.open_chat()
        self.assertEqual(urlparse(r["Location"]).netloc, "wa.me")
        self.assertIsNone(MessageLog.objects.get().sender)
        self.assertEqual(self.client.get(reverse("crm:message_compose")).status_code, 200)

    def test_wa_link_helper(self):
        self.assertTrue(messaging.wa_link("9811111111", "a b").startswith("https://wa.me/9779811111111?text=a%20b"))
        self.assertTrue(messaging.wa_link("9811111111", "a b", "WEB").startswith("https://web.whatsapp.com/send?phone=9779811111111&text=a%20b"))
