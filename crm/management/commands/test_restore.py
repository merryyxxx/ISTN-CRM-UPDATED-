import gzip
import sqlite3
from pathlib import Path

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


def check_backup(path):
    """Decrypt a backup, load it into a throwaway in-memory database and count rows."""
    try:
        sql = gzip.decompress(Fernet(settings.BACKUP_ENCRYPTION_KEY.encode()).decrypt(Path(path).read_bytes())).decode()
        db = sqlite3.connect(":memory:")
        db.executescript(sql)
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("integrity check failed")
        return {t: db.execute(f'SELECT COUNT(*) FROM "crm_{t}"').fetchone()[0]
                for t in ("lead", "student", "enrollment", "payment")}
    except Exception as exc:
        raise CommandError(f"Restore test FAILED for {path}: {type(exc).__name__} {exc}")


class Command(BaseCommand):
    help = "Check that a backup (default: the newest) can be restored. SQLite backups only."

    def add_arguments(self, parser):
        parser.add_argument("file", nargs="?")

    def handle(self, *args, **opts):
        files = sorted(Path(settings.BACKUP_DIR).glob("istn-*.gz.enc"))
        path = opts["file"] or (files[-1] if files else None)
        if not path:
            raise CommandError("No backup found. Run backup_db first.")
        counts = check_backup(path)
        self.stdout.write(self.style.SUCCESS(f"Restore test passed: {path} {counts}"))
