import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet
from django.test import SimpleTestCase
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent


def run(*args, env=None, cwd=ROOT):
    full = {**os.environ, **(env or {})}
    return subprocess.run([sys.executable, *args], cwd=cwd, env=full, capture_output=True, text=True, timeout=120)


def make_env(*args):
    d = tempfile.mkdtemp()
    out = Path(d) / ".env"
    res = run("make_env.py", *args, "--output", str(out))
    return res, out


class MakeEnvTests(SimpleTestCase):
    def test_local_file_has_fresh_valid_keys_and_local_settings(self):
        res, out = make_env("local")
        self.assertEqual(res.returncode, 0, res.stderr)
        v = dotenv_values(out)
        for name in ("FIELD_ENCRYPTION_KEYS", "BLIND_INDEX_KEY", "BACKUP_ENCRYPTION_KEY"):
            Fernet(v[name].encode())                                  # a real, valid 32-byte key
        self.assertGreater(len(v["DJANGO_SECRET_KEY"]), 60)
        self.assertEqual((v["DJANGO_DEBUG"], v["REQUIRE_2FA"], v["SECURE_SSL_REDIRECT"]), ("True", "False", "False"))
        self.assertIn("127.0.0.1", v["DJANGO_ALLOWED_HOSTS"])

    def test_keys_are_never_printed(self):
        res, out = make_env("local")
        for secret in ("DJANGO_SECRET_KEY", "FIELD_ENCRYPTION_KEYS", "BLIND_INDEX_KEY", "BACKUP_ENCRYPTION_KEY", "LEAD_API_KEY"):
            self.assertNotIn(dotenv_values(out)[secret], res.stdout + res.stderr)

    def test_every_run_makes_different_keys(self):
        a = dotenv_values(make_env("local")[1])
        b = dotenv_values(make_env("local")[1])
        for name in ("DJANGO_SECRET_KEY", "FIELD_ENCRYPTION_KEYS", "BLIND_INDEX_KEY"):
            self.assertNotEqual(a[name], b[name])

    def test_production_file(self):
        data = tempfile.mkdtemp()
        res, out = make_env("production", "--domain", "crm.example.com", "--data-dir", data)
        self.assertEqual(res.returncode, 0, res.stderr)
        v = dotenv_values(out)
        self.assertEqual(v["DJANGO_DEBUG"], "False")
        self.assertEqual(v["DJANGO_ALLOWED_HOSTS"], "crm.example.com")
        self.assertEqual(v["DJANGO_CSRF_TRUSTED_ORIGINS"], "https://crm.example.com")
        self.assertEqual((v["REQUIRE_2FA"], v["SECURE_SSL_REDIRECT"], v["SECURE_HSTS_SECONDS"], v["PROXY_COUNT"]),
                         ("True", "True", "3600", "0"))
        self.assertEqual(v["DATABASE_URL"], f"sqlite:///{data}/db.sqlite3")
        self.assertEqual(v["BACKUP_DIR"], f"{data}/backups")
        self.assertTrue(v["ADMIN_URL"].startswith("manage-") and v["ADMIN_URL"].endswith("/"))
        self.assertNotEqual(v["ADMIN_URL"], "admin/")
        self.assertTrue((Path(data) / "backups").is_dir())
        self.assertIn(v["ADMIN_URL"], res.stdout)                      # the admin address is shown, keys are not

    def test_file_is_private_on_unix(self):
        if os.name != "posix":
            self.skipTest("file modes are a Unix feature")
        out = make_env("local")[1]
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

    def test_never_overwrites_without_force_and_keeps_a_backup_with_force(self):
        res, out = make_env("local")
        original = out.read_text()
        again = run("make_env.py", "local", "--output", str(out))
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(out.read_text(), original)                    # untouched
        forced = run("make_env.py", "local", "--output", str(out), "--force")
        self.assertEqual(forced.returncode, 0)
        self.assertNotEqual(out.read_text(), original)
        backups = list(out.parent.glob(".env.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), original)             # old keys are not lost

    def test_bad_arguments_are_refused(self):
        self.assertNotEqual(run("make_env.py", "production", "--output", "/tmp/x-no.env").returncode, 0)
        self.assertNotEqual(run("make_env.py", "production", "--domain", "https://crm.example.com", "--output", "/tmp/x-no.env").returncode, 0)
        self.assertNotEqual(run("make_env.py", "production", "--domain", "crm.example.com", "--data-dir", "relative/path",
                                "--output", "/tmp/x-no.env").returncode, 0)

    def test_generated_production_env_passes_django_deploy_check(self):
        data = tempfile.mkdtemp()
        res, out = make_env("production", "--domain", "crm.example.com", "--data-dir", data)
        env = {k: v for k, v in dotenv_values(out).items() if v is not None}
        env["PATH"] = os.environ.get("PATH", "")
        proc = subprocess.run([sys.executable, "manage.py", "check", "--deploy"], cwd=ROOT, capture_output=True, text=True,
                              env={**{k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")}, **env}, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        issues = [l for l in proc.stderr.splitlines() + proc.stdout.splitlines() if "security.W" in l or "security.E" in l]
        self.assertTrue(all("W021" in l for l in issues), issues)       # only the optional HSTS-preload note


class HostingSettingsTests(SimpleTestCase):
    def setting(self, expr, **env):
        code = ("import os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'; "
                "from django.conf import settings; print(" + expr + ")")
        res = run("-c", code, env={"DJANGO_DEBUG": "True", **env})
        self.assertEqual(res.returncode, 0, res.stderr[-600:])
        return res.stdout.strip().splitlines()[-1]

    def test_forwarded_address_header_is_ignored_when_no_proxy_is_in_front(self):
        self.assertEqual(self.setting("settings.AXES_IPWARE_META_PRECEDENCE_ORDER", PROXY_COUNT="0"), "('REMOTE_ADDR',)")
        self.assertIn("HTTP_X_FORWARDED_FOR", self.setting("settings.AXES_IPWARE_META_PRECEDENCE_ORDER", PROXY_COUNT="1"))

    def test_sqlite_waits_for_a_busy_database(self):
        self.assertEqual(self.setting("settings.DATABASES['default']['OPTIONS']['timeout']"), "20")

    def test_database_can_live_outside_the_app_folder(self):
        d = tempfile.mkdtemp()
        self.assertEqual(self.setting("settings.DATABASES['default']['NAME']", DATABASE_URL=f"sqlite:///{d}/db.sqlite3"),
                         f"{d}/db.sqlite3")


class PassengerEntryTests(SimpleTestCase):
    def test_passenger_wsgi_exposes_the_application(self):
        import passenger_wsgi
        self.assertTrue(callable(passenger_wsgi.application))

    def test_requirements_are_split_for_shared_hosting(self):
        core = (ROOT / "requirements.txt").read_text().lower()
        self.assertNotIn("gunicorn", core)
        self.assertNotIn("psycopg2", core)
        for needed in ("django", "reportlab", "openpyxl", "whitenoise", "django-axes"):
            self.assertIn(needed, core)
        vps = (ROOT / "requirements-vps.txt").read_text().lower()
        self.assertIn("-r requirements.txt", vps)
        self.assertIn("gunicorn", vps)
        self.assertIn("psycopg2-binary", vps)
