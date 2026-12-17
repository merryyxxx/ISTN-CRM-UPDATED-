# ISTN CRM

A private management system for IT Skills Training Nepal: **leads → students → fees → finance**, WhatsApp fee reminders, voice commands, and strong data protection. Built with Django.

## What is inside

| Area | What it does |
|---|---|
| **Leads (spreadsheet)** | Google-Sheets-style grid with **a tab per course**: type straight into cells (auto-saves), Enter / arrow keys move like a sheet, paste rows from Google Sheets or Excel, sort, filter, select rows to message, move or change status in bulk. Pipeline New → Contacted → Counselled → Follow-up → Enrolled / Lost, follow-up dates, last-contacted, one-click "Enrol as student". |
| **Students & enrolments** | Profiles, courses, batches, special fees and discounts, installment plans. The Students page has **a tab per enrolment month** (Nov 2026, Oct 2026 …) showing who enrolled then, with course, class timing, fee, paid and pending, month totals, and search / course / fee-status filters. A student who enrolled in two months appears under both; an **All students** tab keeps the full list. |
| **Fees** | Payments (cash, bank, eSewa, Khalti, Fonepay, ConnectIPS, cheque), numbered receipts (`ISTN-2026-0001`), printable receipt, void instead of delete, pending / overdue dashboard. |
| **WhatsApp** | (1) **Follow-up button** on every lead, student and fee page and in every grid row: opens that person's chat with a personalised message typed in. (2) **Bulk messaging**: choose leads of a sheet, students of a course or students with pending fees, write once with `{name}` `{course}` placeholders, then open the chats one by one in a guided queue, or send automatically through the WhatsApp API with an approved template. (3) **Automatic fee reminders** on a daily schedule with delivery tracking and STOP opt-out. Reusable message templates, full message history. |
| **Spreadsheet import** | Owner-only. Imports your monthly enrolment / fees / expenses sheets with a preview, a month-by-month check against your sheet's own totals, warnings for messy rows, and one-click undo. |
| **PDF fee bills** | One click on a course or a student produces a PDF bill: total fee, discount, fee paid so far, the **balance due for clearance**, payments received, installment plan with Paid / Overdue / Due today / Upcoming, what is due now and the next due date, and your payment instructions. A statement covers all of a student's courses with grand totals. |
| **Finance** | Income vs expenses, by course / method / category, last 12 months, CSV exports for your accountant and IRD preparation. |
| **Voice commands** | "Add Ram Shrestha 9841234567 as new enrolment in Digital Marketing" → confirmation card → saved. Also leads, payments, reminders and dues lookup. |
| **Security** | See below. |
| **Lead API** | `POST /api/leads/` so your website form, Make.com, n8n or Meta lead ads can push leads straight in. |

## 1. Run it on your computer (5 minutes)

**Windows (PowerShell), one line at a time:**

```powershell
python -m venv venv
venv\Scripts\activate                 # the prompt must now start with (venv)
python -m pip install -r requirements.txt
python make_env.py local               # creates the .env file with fresh secret keys (they are not shown)
python manage.py migrate
python manage.py createsuperuser       # this account becomes the OWNER
python manage.py seed_defaults
python manage.py runserver
```

**Mac / Linux:**

```bash
python3 -m venv venv && source venv/bin/activate
python -m pip install -r requirements.txt
python make_env.py local
python manage.py migrate && python manage.py createsuperuser && python manage.py seed_defaults
python manage.py runserver
```

Open http://127.0.0.1:8000 and sign in, then **import your spreadsheet** (section 2a). If PowerShell blocks `activate`, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

`make_env.py` refuses to replace an existing `.env`, because new keys would make data saved with the old keys unreadable. If your existing `.env` only has keys and the page says "Invalid HTTP_HOST header", add the local settings instead (Windows):

```powershell
Add-Content .env ""
Add-Content .env "DJANGO_DEBUG=True"
Add-Content .env "DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1"
Add-Content .env "REQUIRE_2FA=False"
Add-Content .env "SECURE_SSL_REDIRECT=False"
```

## 1b. Hosting on Himalayan Host (cPanel)

The complete step-by-step guide is in **`deploy/HOSTING_CPANEL.md`**. In short: create an address and HTTPS, create the app under **Setup Python App** (startup file `passenger_wsgi.py`, entry point `application`, Python 3.10 or newer), upload and extract the zip in your home folder, `pip install -r requirements.txt`, run `python make_env.py production --domain YOUR-ADDRESS --data-dir /home/USERNAME/istn_data`, then `migrate`, `createsuperuser`, `seed_defaults`, `collectstatic`, restart, and add two cron jobs (reminders and backups). Checklist and troubleshooting table included.

## 2. Put it on a server (recommended: a small Ubuntu VPS, not shared hosting)

Why not shared hosting: for student and fee data you need control over encryption, backups, the firewall and HTTPS. A 1 GB VPS is enough.

```bash
# as root on a fresh Ubuntu 22.04/24.04 server
timedatectl set-timezone Asia/Kathmandu
apt update && apt install -y python3-venv python3-dev libpq-dev postgresql nginx certbot python3-certbot-nginx ufw git
ufw allow OpenSSH && ufw allow 'Nginx Full' && ufw enable
adduser --disabled-password istn
sudo -u postgres psql -c "CREATE USER istn WITH PASSWORD 'CHANGE-THIS';" -c "CREATE DATABASE istn_crm OWNER istn;"

# upload this folder to /srv/istn_crm, then as user istn:
cd /srv/istn_crm && python3 -m venv venv && venv/bin/pip install -r requirements-vps.txt
cp .env.example .env && chmod 600 .env
venv/bin/python manage.py generate_keys        # paste into .env, set DATABASE_URL, DJANGO_ALLOWED_HOSTS, CSRF origins
set -a && . ./.env && set +a
venv/bin/python manage.py migrate && venv/bin/python manage.py collectstatic --noinput
venv/bin/python manage.py createsuperuser && venv/bin/python manage.py seed_defaults
venv/bin/python manage.py check --deploy
```

Then copy `deploy/gunicorn.service` → `/etc/systemd/system/istn-crm.service`, `deploy/nginx.conf` → nginx, run `certbot --nginx -d crm.yourdomain.com`, and install `deploy/crontab.example` (daily reminders + daily encrypted backup). Point a DNS record for `crm.yourdomain.com` at the server first.

On first sign-in each user is made to set up **two-factor authentication** (Google Authenticator / Microsoft Authenticator / Authy).

## 2a. Import your existing spreadsheet (do this first)

1. In Google Sheets: **File → Download → Comma-separated values (.csv)** (or Tab-separated, or upload the .xlsx).
2. In the app (as Owner): **Import spreadsheet** → choose the file → pick a date for the first sheet, the one titled "NEW ENROLLMENTS 2026", because its title has no month. Every other block takes its month from its title ("JUNE 2026 ENROLLMENT" and so on).
3. Read the preview. The table compares each month with the totals written in your own sheet; a red difference points at a month to look at. **Things to check** lists messy rows (invalid phones, blank fees, rows with no name, possible duplicates). Nothing is saved yet.
4. Press **Import now**. Changed your mind? **Undo this import** removes everything it added (not possible once someone has added new payments to those students).

How the sheet is read: each student row becomes a student, an enrolment and one payment (receipt numbers like `IMP-2026-0001`, so they never clash with real receipts); the **left** column wins if it disagrees with fee minus paid (a smaller "left" becomes a discount); expenses become categorised expense records, with refunds, food, salaries and so on; course names and typos are mapped to your 13 courses (for example "Digital + Graphic", "Digital marketing 15 days", "1.5 months Data Science"); class timings become batches; notes such as "left due to problem" or "changed her mind" mark the enrolment as dropped so it leaves the pending list. Course default fees are learned from the fees you actually charged. Phone numbers are fixed (spaces, dashes, +977) and invalid ones are blanked and kept in the notes so you can correct them.

Command-line alternative: `python manage.py import_sheets file.csv --dry-run`, then without `--dry-run`.

## 2b. Leads like Google Sheets, with WhatsApp follow-up

* **Leads** opens the first sheet. Make one tab per course with **+ New sheet** and pick the course so new rows fill it in. `seed_defaults` already created one tab per course.
* Type in the last (blank) row and press Enter to add a lead; edit any cell and it saves. **Paste rows** accepts cells copied from Google Sheets (Name, Phone, Course, Source, Notes, or with a header row). Phones already in your leads are skipped.
* Tick rows to **Message selected**, **Move to** another sheet or **Set status**. **Message this sheet** messages the whole tab.
* Each row's **WhatsApp** link opens that person's chat with the message chosen in the toolbar, logs it and marks the lead Contacted with a last-contact date.
* **Send messages** (sidebar): pick the audience, write once, check the per-person preview, then either **Open chats one by one** (recommended: opens each chat in WhatsApp with the message typed in, you press Send; works for any number, free, no approval, no ban risk) or **Send automatically** through the WhatsApp API (needs a Meta-approved template, set up under **Templates**).
* Honest limit: WhatsApp's own rules do not allow automatic cold bulk messages without approved templates and the person's consent, so the click-through queue is the practical default for bulk lead follow-up.

## 2c. Choosing which WhatsApp number to send from

Your three numbers (9714382328, 9807960480, 9747726214) are added when you run `python manage.py migrate`. The owner can rename them, add or switch them off under **WhatsApp numbers** in the sidebar.

A **Send from** choice appears next to the WhatsApp buttons and on the Send messages page. It is saved with every message in Message history and shown at the top of a bulk queue. Be aware of one limit: **WhatsApp itself decides the real sender**. A chat link cannot switch accounts, so the message goes from whichever WhatsApp account is logged in where the chat opens. Keep each number logged in in its own place: the WhatsApp Business app on that number's phone, or one Chrome / Edge profile per number signed in to WhatsApp Web (and set that number to open chats in WhatsApp Web). Then pick the matching number in the CRM.

## 2d. PDF bills

* **Course bill:** open a student's course (fee page) and press **Bill (PDF)**, or press **Bill** on a row of **Pending fees**.
* **Statement for all courses:** open the student and press **Statement (PDF)**.
* The PDF opens in a new tab, ready to print or save. To send it on WhatsApp, save it and attach it in the chat (a chat link cannot attach files).
* To print how to pay on bills that still have a balance, set `INSTITUTE_PAYMENT_INFO` in `.env`, with lines separated by `|`, for example `eSewa / Khalti: 98XXXXXXXX | Bank: ISTN, A/C 0123456789`.
* Voided payments are not counted. Dropped enrolments are left out of statements.
* Names print in English letters. Characters the PDF cannot draw (such as Devanagari) show as `?`, so a name is never printed wrongly.

## 3. Connect WhatsApp (only needed for automatic sending and fee reminders)

Until you do this, every reminder is **simulated** (saved in WhatsApp messages, nothing is sent), so you can test safely.

1. Create a Meta Business account and a WhatsApp Business app in <https://developers.facebook.com>. Add and verify your sending number.
2. Create a **System User** with a permanent token (permission: `whatsapp_business_messaging`) → `WHATSAPP_TOKEN`. Copy the phone number ID → `WHATSAPP_PHONE_NUMBER_ID`.
3. In WhatsApp Manager → Message templates, create two **Utility** templates in English:

   `fee_reminder`
   > Namaste {{1}}, a friendly reminder from IT Skills Training Nepal: your fee of Rs. {{2}} for {{3}} is due on {{4}}. Please clear it at your earliest convenience. Thank you.

   `fee_overdue`
   > Namaste {{1}}, a reminder from IT Skills Training Nepal: your fee of Rs. {{2}} for {{3}} was due on {{4}}. Please clear it at your earliest convenience. Thank you.

   Optional footer on both: *Reply STOP to opt out.* Wait for approval. If you change the wording, change `BODY_UPCOMING` / `BODY_OVERDUE` in `crm/whatsapp.py` too (they are only the preview saved in the log).
4. Webhook (delivery status + STOP replies): callback URL `https://crm.yourdomain.com/webhooks/whatsapp/`, verify token = `WHATSAPP_VERIFY_TOKEN`, subscribe to `messages`. Put the app secret in `WHATSAPP_APP_SECRET`. Unsigned webhooks are rejected.
5. Test with one student (your own number), then enable the daily cron.

Rules: only message students who agreed to be contacted; a student who replies STOP is never messaged again.

## 4. Voice commands

* Open **Voice command**, click the microphone, speak (Chrome or Edge recommended; language selector includes Nepali), review the confirmation card, press **Confirm**.
* Default mode `rules` understands simple English sentences and sends nothing outside your server.
* For natural language (and mixed Nepali/English), set `VOICE_LLM_PROVIDER=gemini` + `GEMINI_API_KEY`, or `anthropic` + `ANTHROPIC_API_KEY`. The spoken sentence, including names and phone numbers, is then sent to that provider to be understood. If it is unavailable the system falls back to `rules`.
* The AI never writes to the database. It only proposes a request that the system validates against real records and your role. You always confirm first, and every confirmed command is audited.

## 5. Lead API (website, Make.com, n8n, Meta lead ads)

Set `LEAD_API_KEY` in `.env`, then:

```bash
curl -X POST https://crm.yourdomain.com/api/leads/ \
  -H "X-API-Key: YOUR_KEY" -H "Content-Type: application/json" \
  -d '{"name":"Gita Rai","phone":"9801112233","course":"Python","source":"facebook","message":"Wants evening batch"}'
```

Duplicates (same phone) are not created twice. In Make.com / n8n use an HTTP module with the same URL, header and JSON body. Never put the key in browser JavaScript; call the API from your website's server code.

## 6. Roles

| | Owner | Counsellor | Accountant |
|---|:-:|:-:|:-:|
| Leads sheets and follow-up messages | ✔ | ✔ | – |
| Students & enrol | ✔ | ✔ | view |
| See fees | ✔ | ✔ (read-only) | ✔ |
| Record payments, installment plans, void | ✔ | – | ✔ |
| WhatsApp fee reminders | ✔ | – | ✔ |
| Bulk WhatsApp to students / pending fees | ✔ | students only | ✔ |
| Import spreadsheet | ✔ | – | – |
| Finance, expenses, CSV exports | ✔ | – | ✔ |
| Voice commands (limited to what the role may do) | ✔ | ✔ | ✔ |
| Audit log, users, courses | ✔ | – | – |

## 7. How your data is protected

* **Encrypted at rest (field level):** phone numbers, guardian phone, address, ID number, notes, voice transcripts and 2FA secrets are encrypted with Fernet (AES + HMAC) before they reach the database. A stolen database file or backup is unreadable without your keys. Phones also get an HMAC "blind index" so search by number works without storing it in clear.
* **Sign-in:** password (min 10 chars, Argon2 hashing), mandatory two-factor codes, lock-out after 5 failed attempts, 30-minute idle logout, secure cookies, HTTPS-only with HSTS.
* **Access control:** role permissions on every page and every voice command; Django admin is hidden behind `ADMIN_URL` and also requires password + 2FA.
* **Audit log:** every create / change / delete, student profile views, receipt views, CSV exports, logins and failed logins, voice and reminder actions. It records *which fields* changed, never their values.
* **No hard deletes of money:** receipts are voided with a reason, never deleted.
* **Backups:** `python manage.py backup_db` writes a compressed, encrypted backup (cron does it nightly, keeps 30). Copy them off the server too (another machine or cloud storage). Restore: `python manage.py decrypt_backup FILE out.sql`, then `psql istn_crm < out.sql`.
* **Webhook & API:** signature-checked WhatsApp webhook, API-key-protected lead endpoint with constant-time comparison.
* CSV exports neutralise spreadsheet formula injection.

**Keep safe:** your `.env` file and an offline copy of `FIELD_ENCRYPTION_KEYS` and `BACKUP_ENCRYPTION_KEY` (password manager + a printed copy). **If these keys are lost, encrypted data and backups cannot be recovered.** To rotate the field key, put the new key first: `FIELD_ENCRYPTION_KEYS=newkey,oldkey`. Never change `BLIND_INDEX_KEY` after you have data.

Also: use unique strong passwords, remove staff accounts when people leave (untick *Active*), keep the server updated (`apt upgrade`), and use SSH keys instead of passwords.

## 8. Daily use

1. Lead arrives (ad, website, walk-in) → **Leads** (or by voice, or automatically through the API).
2. Counsellor adds notes and a follow-up date. The dashboard lists follow-ups due today.
3. Lead decides → **Enrol as student** → pick course, adjust fee/discount → create an **installment plan** (or set a due date).
4. Accountant records each payment → receipt prints or saves as PDF.
5. Every morning the system reminds students automatically. **Pending fees** shows who is overdue and lets you remind anyone manually.
6. **Finance** gives monthly and fiscal-year totals. "This fiscal year" starts on 16 July (about Shrawan 1), so adjust the dates if needed.

## 9. Good to know

* Dates are shown in AD. Nepali (BS) dates are not included yet.
* Other income (not course fees) is not tracked yet. Expenses and course fees are.
* Tests: `python manage.py test` (140 tests covering encryption, fee math, reminders, permissions, voice, API, 2FA, the spreadsheet importer, the leads grid, WhatsApp messaging and sending numbers, month tabs and PDF bills).
* The WhatsApp live send and the Gemini/Claude voice parsing need your credentials, so they could only be tested in simulation here. Test both once with your own number and a few sample sentences.

## Added features
Remind today, attendance, certificates, conversion report, BS dates, off-server backups.
Set BACKUP_COPY_DIR (synced Google Drive folder) or BACKUP_RCLONE_REMOTE in .env, run `python manage.py backup_db`, then `python manage.py test_restore`.
