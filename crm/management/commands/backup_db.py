import gzip
import io
import shutil
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from .test_restore import check_backup


class Command(BaseCommand):
    help = "Create an encrypted, compressed database backup in BACKUP_DIR and prune old ones."

    def add_arguments(self, parser):
        parser.add_argument("--keep", type=int, default=30, help="How many backups to keep (default 30)")

    def handle(self, *args, **opts):
        if not settings.BACKUP_ENCRYPTION_KEY:
            raise CommandError("BACKUP_ENCRYPTION_KEY is not set (python manage.py generate_keys).")
        db = settings.DATABASES["default"]
        engine = db["ENGINE"]
        if engine.endswith("sqlite3"):
            src = sqlite3.connect(db["NAME"])
            buf = io.StringIO()
            for line in src.iterdump():
                buf.write(line + "\n")
            raw = buf.getvalue().encode()
            ext = "sql"
        elif "postgresql" in engine:
            env = {"PGPASSWORD": db.get("PASSWORD") or "", "PATH": "/usr/bin:/bin:/usr/local/bin"}
            cmd = ["pg_dump", "-h", db.get("HOST") or "localhost", "-p", str(db.get("PORT") or 5432),
                   "-U", db.get("USER") or "", "--no-owner", db["NAME"]]
            res = subprocess.run(cmd, capture_output=True, env=env)
            if res.returncode:
                raise CommandError("pg_dump failed: " + res.stderr.decode()[:300])
            raw, ext = res.stdout, "sql"
        else:
            raise CommandError(f"Unsupported database engine: {engine}")
        token = Fernet(settings.BACKUP_ENCRYPTION_KEY.encode()).encrypt(gzip.compress(raw))
        out_dir = Path(settings.BACKUP_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_dir.chmod(0o700)
        path = out_dir / f"istn-{datetime.now():%Y%m%d-%H%M%S}.{ext}.gz.enc"
        path.write_bytes(token)
        path.chmod(0o600)
        if ext == "sql" and engine.endswith("sqlite3"):
            check_backup(path)
        failed = []
        if settings.BACKUP_COPY_DIR:
            try:
                target = Path(settings.BACKUP_COPY_DIR)
                target.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target / path.name)
            except OSError as exc:
                failed.append(f"folder copy: {exc}")
        if settings.BACKUP_RCLONE_REMOTE:
            try:
                subprocess.run(["rclone", "copy", str(path), settings.BACKUP_RCLONE_REMOTE],
                               check=True, capture_output=True, timeout=600)
            except (OSError, subprocess.SubprocessError) as exc:
                failed.append(f"rclone: {exc}")
        if failed:
            raise CommandError(f"Backup saved at {path}, but the off-server copy failed: " + "; ".join(failed))
        if not (settings.BACKUP_COPY_DIR or settings.BACKUP_RCLONE_REMOTE):
            self.stdout.write(self.style.WARNING("No off-server copy is configured."))
        old = sorted(out_dir.glob("istn-*.gz.enc"))[:-opts["keep"]]
        for f in old:
            f.unlink()
        self.stdout.write(self.style.SUCCESS(f"Backup written: {path} ({len(token) // 1024} KB)."))
