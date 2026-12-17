from cryptography.fernet import Fernet
import secrets
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Print fresh secrets for your .env file. Store them safely - losing the encryption key means losing the data."

    def handle(self, *args, **opts):
        self.stdout.write(f"DJANGO_SECRET_KEY={secrets.token_urlsafe(64)}")
        self.stdout.write(f"FIELD_ENCRYPTION_KEYS={Fernet.generate_key().decode()}")
        self.stdout.write(f"BLIND_INDEX_KEY={Fernet.generate_key().decode()}")
        self.stdout.write(f"BACKUP_ENCRYPTION_KEY={Fernet.generate_key().decode()}")
        self.stdout.write(f"LEAD_API_KEY={Fernet.generate_key().decode().rstrip('=')}")
        self.stdout.write(f"WHATSAPP_VERIFY_TOKEN={Fernet.generate_key().decode().rstrip('=')[:24]}")
