import gzip
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Decrypt a backup to a plain .sql file you can restore with psql / sqlite3."

    def add_arguments(self, parser):
        parser.add_argument("backup")
        parser.add_argument("output")

    def handle(self, *args, **opts):
        try:
            data = Fernet(settings.BACKUP_ENCRYPTION_KEY.encode()).decrypt(Path(opts["backup"]).read_bytes())
        except InvalidToken:
            raise CommandError("Wrong BACKUP_ENCRYPTION_KEY or corrupted file.")
        out = Path(opts["output"])
        out.write_bytes(gzip.decompress(data))
        out.chmod(0o600)
        self.stdout.write(self.style.SUCCESS(f"Decrypted to {out}. Delete it after restoring."))
