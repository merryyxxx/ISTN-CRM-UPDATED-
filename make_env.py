#!/usr/bin/env python3
"""Create a ready-to-use .env file with FRESH secret keys.

The keys are written into the file only. They are never printed, so they cannot end up in a chat,
a screenshot or a terminal log.

  python make_env.py local                         # for trying the app on your own computer
  python make_env.py production --domain crm.example.com --data-dir /home/USERNAME/istn_data
                                                   # for the live server (database kept outside the web folder)

It refuses to overwrite an existing .env (that could lock you out of encrypted data).
Use --force only if you understand that the old keys are kept in a .env.bak-... copy.
Needs only Python itself, no packages.
"""
import argparse
import base64
import os
import secrets
import shutil
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent


def fernet_key():
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def token(nbytes=32):
    return secrets.token_urlsafe(nbytes)


def build(mode, domain="", data_dir=""):
    lines = [
        "# Created by make_env.py. KEEP THIS FILE PRIVATE and keep a backup copy somewhere safe",
        "# (password manager or USB drive). If the encryption keys are lost, encrypted data cannot be recovered.",
        "",
        f"DJANGO_SECRET_KEY={token(64)}",
        f"FIELD_ENCRYPTION_KEYS={fernet_key()}",
        f"BLIND_INDEX_KEY={fernet_key()}",
        f"BACKUP_ENCRYPTION_KEY={fernet_key()}",
        f"LEAD_API_KEY={token(24)}",
        f"WHATSAPP_VERIFY_TOKEN={token(16)}",
        "",
    ]
    if mode == "local":
        lines += ["# Settings for trying the app on your own computer only",
                  "DJANGO_DEBUG=True", "DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1",
                  "REQUIRE_2FA=False", "SECURE_SSL_REDIRECT=False", "BACKUP_DIR=backups"]
        return "\n".join(lines) + "\n", ""
    admin_path = f"manage-{token(6)}/"
    lines += ["# Settings for the live server",
              "DJANGO_DEBUG=False",
              f"DJANGO_ALLOWED_HOSTS={domain}",
              f"DJANGO_CSRF_TRUSTED_ORIGINS=https://{domain}",
              f"ADMIN_URL={admin_path}",
              "REQUIRE_2FA=True",
              "SECURE_SSL_REDIRECT=True",
              "# Start low. After you have confirmed the https site works for a few days, raise to 31536000.",
              "SECURE_HSTS_SECONDS=3600",
              "# 0 = no reverse proxy in front of the app (usual on cPanel). Use 1 behind nginx or Cloudflare.",
              "PROXY_COUNT=0",
              "SESSION_IDLE_MINUTES=30"]
    if data_dir:
        d = Path(data_dir)
        lines += [f"DATABASE_URL=sqlite:///{d / 'db.sqlite3'}", f"BACKUP_DIR={d / 'backups'}"]
    return "\n".join(lines) + "\n", admin_path


def main():
    p = argparse.ArgumentParser(description="Create a .env file with fresh secret keys.")
    p.add_argument("mode", choices=["local", "production"])
    p.add_argument("--domain", help="production: the address of the site, e.g. crm.example.com (no https://)")
    p.add_argument("--data-dir", help="production: absolute folder OUTSIDE the web folder for the database and backups")
    p.add_argument("--output", default=str(HERE / ".env"), help="where to write the file (default: .env next to this script)")
    p.add_argument("--force", action="store_true", help="replace an existing file (the old one is copied to .env.bak-...)")
    a = p.parse_args()

    if a.mode == "production":
        if not a.domain:
            sys.exit("Production mode needs --domain, for example: --domain crm.example.com")
        if "://" in a.domain or "/" in a.domain:
            sys.exit("Give the domain only, without https:// or a path, for example: crm.example.com")
        if a.data_dir and not os.path.isabs(a.data_dir):
            sys.exit("--data-dir must be a full path, for example: /home/USERNAME/istn_data")

    out = Path(a.output)
    if out.exists():
        if not a.force:
            sys.exit(f"{out} already exists, so I did not touch it. If it works, keep it.\n"
                     "Replacing it creates NEW keys, and anything already saved with the old keys becomes unreadable. "
                     "Use --force only if you are sure.")
        backup = out.with_name(out.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(out, backup)
        print(f"Old file kept as {backup.name}")

    content, admin_path = build(a.mode, a.domain or "", a.data_dir or "")
    if a.mode == "production" and a.data_dir:
        for sub in ("", "backups"):
            path = Path(a.data_dir) / sub
            path.mkdir(parents=True, exist_ok=True)
            try:
                path.chmod(0o700)
            except OSError:
                pass
    out.write_text(content, encoding="utf-8")
    try:
        out.chmod(0o600)
    except OSError:
        pass
    print(f"Created {out}  (fresh secret keys written to the file; they are not shown here)")
    if admin_path:
        print(f"Admin page address: https://{a.domain}/{admin_path}   (note it down)")
    print("Next: keep a private backup copy of this file. Never paste its contents into emails or chats.")


if __name__ == "__main__":
    main()
