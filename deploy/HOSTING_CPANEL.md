# Hosting the ISTN CRM on Himalayan Host (cPanel)

Replace `USERNAME` with your cPanel username and `crm.itskillstrainingnp.com` with your own address everywhere below.

## 0. Check two things first

1. **Does your hosting have "Setup Python App"?** Log in to cPanel and look in the **Software** section. It is only on some servers (CloudLinux). If you cannot see it, ask Himalayan Host support to enable it for your plan, or use their VPS and follow section 2 of `README.md` instead.
2. **Which Python versions does it offer?** You need **3.10 or newer** (3.11 or 3.12 is best). If it only offers 3.9 or older, ask support for a newer version or use a VPS.

Good to know: this guide uses a **SQLite** database (a single file, no database setup). That is fine for an institute office with a handful of staff. If you later have many people saving at the same moment, move to a VPS with PostgreSQL.

## 1. Create an address and HTTPS

1. cPanel → **Domains** (or **Subdomains**) → create `crm.itskillstrainingnp.com`. A subdomain keeps the CRM separate from your website.
2. cPanel → **SSL/TLS Status** → run **AutoSSL** (free certificate) for that address. Wait until `https://crm.itskillstrainingnp.com` shows a padlock, even if the page itself is empty.

## 2. Create the Python app

cPanel → **Setup Python App** → **Create Application**:

| Field | Value |
|---|---|
| Python version | 3.11 or 3.12 (at least 3.10) |
| Application root | `istn_crm` |
| Application URL | `crm.itskillstrainingnp.com` |
| Application startup file | `passenger_wsgi.py` |
| Application Entry point | `application` |

Press **Create**. The page then shows a line starting with `source /home/USERNAME/virtualenv/istn_crm/3.11/bin/activate`. Copy it somewhere, you will need it.

## 3. Upload the project

1. cPanel → **File Manager** → open your **home folder** (`/home/USERNAME`, not a folder inside it).
2. **Upload** `istn_crm.zip`, then right-click it → **Extract**. This puts the files in `/home/USERNAME/istn_crm` and replaces the placeholder `passenger_wsgi.py` with the right one.
3. Make sure nothing from this project is inside `public_html`. The app folder must stay outside it.

## 4. Install the packages

cPanel → **Terminal** (or SSH). Paste the `source …` line from step 2, then:

```bash
cd ~/istn_crm
pip install -r requirements.txt
```
(The **Run Pip Install** button on the Python App page does the same.)

## 5. Create the settings file with new secret keys

```bash
python make_env.py production --domain crm.itskillstrainingnp.com --data-dir /home/USERNAME/istn_data
```
This creates `.env` (new secret keys, written only into the file, never shown) and the folder `istn_data` for the database and backups, outside the web folder. It prints your **admin page address**, so write it down.

Important: **download a copy of `.env` and keep it somewhere private** (password manager or USB drive). If it is lost, the encrypted data and backups cannot be recovered. Never reuse keys you tested with on your computer or pasted anywhere.

## 6. Create the database, your account and the starter data

```bash
python manage.py migrate
python manage.py createsuperuser        # your Owner login: choose a long, unique password
python manage.py seed_defaults
python manage.py collectstatic --noinput
```

## 7. Start it

Python App page → **Restart** (or run `mkdir -p ~/istn_crm/tmp && touch ~/istn_crm/tmp/restart.txt`). Open `https://crm.itskillstrainingnp.com`.

Checklist:
- [ ] The login page appears with the padlock.
- [ ] `http://…` (without the s) sends you to `https://…`.
- [ ] After signing in you are asked to set up **two-factor** with an authenticator app. Do it.
- [ ] **Audit log** shows your sign-in with **your real IP address**. If it shows a server address such as 127.0.0.1, a proxy sits in front of the app: set `PROXY_COUNT=1` in `.env` and restart.

After about a week of problem-free use, raise `SECURE_HSTS_SECONDS` in `.env` from `3600` to `31536000` and restart.

## 8. Set the app up

1. **Import spreadsheet** (sidebar) → upload your CSV → check the preview → import.
2. **Users & courses** (the admin address from step 5): create counsellor and accountant logins.
3. **WhatsApp numbers**: check your three numbers. To print how to pay on bills, add this line to `.env` and restart: `INSTITUTE_PAYMENT_INFO=eSewa / Khalti: 98XXXXXXXX | Bank: …`
4. Editing `.env`: in File Manager click **Settings** (top right) → tick **Show Hidden Files (dotfiles)**. Restart the app after every change.

## 9. Scheduled jobs (daily reminders and backups)

cPanel → **Cron Jobs** → add two jobs. Use the same `python` path as your virtual environment (the line from step 2, but ending in `/bin/python` instead of `/bin/activate`):

- **Fee reminders, every day at 10:00**
  ```
  cd /home/USERNAME/istn_crm && /home/USERNAME/virtualenv/istn_crm/3.11/bin/python manage.py send_fee_reminders >> /home/USERNAME/istn_data/reminders.log 2>&1
  ```
- **Encrypted backup, every night at 02:00**
  ```
  cd /home/USERNAME/istn_crm && /home/USERNAME/virtualenv/istn_crm/3.11/bin/python manage.py backup_db --keep 30 >> /home/USERNAME/istn_data/backup.log 2>&1
  ```
The server clock may not be on Nepal time. Check the time cPanel shows and adjust the hour. Until WhatsApp is connected, reminders are only simulated.

**Backups:** files appear in `~/istn_data/backups`. Download one regularly to your own computer, so a copy exists away from the server. Also ask Himalayan Host what backups your plan includes. To restore: `python manage.py decrypt_backup FILE out.sql`, then `python -c "import sqlite3; c=sqlite3.connect('restored.sqlite3'); c.executescript(open('out.sql').read())"`, then swap that file in as the database (keep the same `.env`).

## 10. Updating later

Upload the new zip to your home folder and extract it (choose overwrite). Your `.env` and `istn_data` are not in the zip, so they are never touched. Then in Terminal:

```bash
cd ~/istn_crm && pip install -r requirements.txt && python manage.py migrate && python manage.py collectstatic --noinput
```
and press **Restart**.

## 11. Security checklist

- [ ] The app folder and `istn_data` are outside `public_html`.
- [ ] `.env` is private (the script sets it so) and a copy is stored safely offline.
- [ ] Two-factor is on for every login. Switch off logins of people who leave (untick Active).
- [ ] The admin address is the random one from step 5, not `/admin/`.
- [ ] You download a backup now and then.
- [ ] You force https in cPanel (Domains → **Force HTTPS Redirect**) as a second layer.

## 12. If something goes wrong

| What you see | What to do |
|---|---|
| Blank page or "Internal Server Error" | Look at the error log: `stderr.log` in the app folder, or cPanel → **Errors** (or Metrics → Errors). Test in Terminal: `python manage.py check` shows the problem in plain words. |
| "Too many redirects" | Set `SECURE_SSL_REDIRECT=False` in `.env`, restart, and use cPanel's **Force HTTPS Redirect** instead. |
| "Invalid HTTP_HOST header" or 400 | `DJANGO_ALLOWED_HOSTS` in `.env` must equal the exact address you type in the browser. |
| "CSRF verification failed" | `DJANGO_CSRF_TRUSTED_ORIGINS` must be `https://` followed by that same address. |
| Page works but looks plain (no colours) | Run `python manage.py collectstatic --noinput`, then Restart. |
| "No module named …" | The packages went to the wrong place. Run the `source …` line first, then `pip install -r requirements.txt` again. |
| `SyntaxError` mentioning `|` or similar | Your Python is older than 3.10. Pick a newer version in Setup Python App. |
| Locked out after wrong passwords | It unlocks itself after an hour. The owner can also run `python manage.py axes_reset` in Terminal. |
