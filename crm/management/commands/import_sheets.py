from datetime import date

from django.core.management.base import BaseCommand, CommandError

from crm import importer
from crm.models import ImportRun


class Command(BaseCommand):
    help = "Import the monthly enrolment/fee/expense spreadsheet (csv, tsv, txt or xlsx). Use --dry-run first."

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--first-block-date", default="2026-05-01",
                            help="Date for the undated first sheet (YYYY-MM-DD)")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **o):
        try:
            first = date.fromisoformat(o["first_block_date"])
        except ValueError:
            raise CommandError("--first-block-date must look like 2026-05-01")
        data = open(o["file"], "rb").read()
        result = importer.parse_upload(o["file"], data, first)
        for b in importer.summarise(result):
            self.stdout.write(f"{b['label']:<48} students {b['students']:>3}  fees {b['fee']:>10}  paid {b['paid']:>10}  "
                              f"expenses {b['expense']:>9}   (sheet says fee {b['sheet_fee']}, paid {b['sheet_paid']}, exp {b['sheet_expense']})")
        self.stdout.write(f"{len(result.warnings)} warning(s)")
        for row, text in result.warnings[:60]:
            self.stdout.write(f"  row {row}: {text}")
        if o["dry_run"]:
            self.stdout.write(self.style.WARNING("Dry run: nothing was saved."))
            return
        run = ImportRun.objects.create(filename=o["file"][-200:], sha256=importer.sha(data), first_block_date=first)
        counts = importer.run_import(result, None, run)
        run.status = ImportRun.Status.DONE
        run.save()
        self.stdout.write(self.style.SUCCESS("Imported: " + ", ".join(f"{v} {k}" for k, v in counts.items())
                                              + f".  Undo is available in the app (Import spreadsheet, run #{run.pk})."))
