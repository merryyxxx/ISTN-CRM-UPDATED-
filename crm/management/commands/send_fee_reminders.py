from django.core.management.base import BaseCommand

from crm import whatsapp


class Command(BaseCommand):
    help = "Send WhatsApp fee reminders that are due today (run daily from cron)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show what would be sent, send nothing")
        parser.add_argument("--limit", type=int, default=None)

    def handle(self, *args, **opts):
        if not whatsapp.is_configured() and not opts["dry_run"]:
            self.stdout.write(self.style.WARNING("WhatsApp is not configured: messages will be SIMULATED."))
        results = whatsapp.run_automatic_reminders(dry_run=opts["dry_run"], limit=opts["limit"])
        for enr, amount, due, result in results:
            self.stdout.write(f"{enr.student.full_name} | {enr.course.name} | Rs. {amount:,.2f} | due {due} | {result}")
        self.stdout.write(self.style.SUCCESS(f"{len(results)} reminder(s) processed."))
