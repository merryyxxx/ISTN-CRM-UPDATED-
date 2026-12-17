from django.core.management.base import BaseCommand

from crm import catalog
from crm.models import Course, LeadSheet, MessageTemplate

TEMPLATES = [
    ("Lead follow-up", "FOLLOWUP",
     "Namaste {name}! This is {institute}. You asked about {course}. Would you like to know the next batch, timing and fee? Happy to help. - {sender}"),
    ("Batch starting soon", "GENERAL",
     "Namaste {name}, a new {course} batch is starting soon at {institute}. Seats are limited. Reply YES and we will share the details."),
    ("Free demo class invite", "FOLLOWUP",
     "Namaste {name}! You are invited to a free demo class for {course} at {institute}. Reply with a time that suits you and we will confirm your seat."),
    ("Fee reminder", "FEE",
     "Namaste {name}, a friendly reminder from {institute}: your fee of Rs. {amount} for {course} is due on {due_date}. Please clear it at your earliest convenience. Thank you."),
    ("Fee overdue", "FEE",
     "Namaste {name}, a reminder from {institute}: your fee of Rs. {amount} for {course} was due on {due_date}. Please clear it at your earliest convenience. Thank you."),
]


class Command(BaseCommand):
    help = "Create the course catalogue, one lead sheet per course, and starter WhatsApp message templates."

    def handle(self, *args, **opts):
        made = 0
        for i, (name, duration) in enumerate(catalog.CANONICAL):
            course, new = Course.objects.get_or_create(name=name, defaults={"duration": duration})
            made += new
            LeadSheet.objects.get_or_create(name=name, defaults={"course": course, "position": (i + 1) * 10})
        LeadSheet.objects.get_or_create(name="General", defaults={"position": 0})
        t_made = sum(MessageTemplate.objects.get_or_create(name=n, defaults={"kind": k, "body": b})[1] for n, k, b in TEMPLATES)
        self.stdout.write(self.style.SUCCESS(
            f"{made} course(s), lead sheets and {t_made} message template(s) created. Course fees start at 0: "
            "import your spreadsheet (fees are learned from it) or set them in the admin."))
