from django.urls import path

from . import views as v
from . import views_extras as vx
from . import views_import as vi
from . import views_messages as vm
from . import views_sheets as vs

app_name = "crm"
urlpatterns = [
    path("", v.dashboard, name="dashboard"),
    # leads
    path("leads/", vs.sheet_index, name="sheet_index"),
    path("leads/all/", v.lead_list, name="lead_list"),
    path("leads/sheet/<str:ref>/", vs.sheet_view, name="sheet_view"),
    path("leads/sheet/<str:ref>/row/", vs.sheet_row, name="sheet_row"),
    path("leads/sheet/<str:ref>/paste/", vs.sheet_paste, name="sheet_paste"),
    path("leads/sheets/new/", vs.sheet_new, name="sheet_new"),
    path("leads/sheets/<int:pk>/edit/", vs.sheet_rename, name="sheet_rename"),
    path("leads/sheets/<int:pk>/delete/", vs.sheet_delete, name="sheet_delete"),
    path("leads/cell/", vs.sheet_cell, name="sheet_cell"),
    path("leads/bulk/", vs.sheet_bulk, name="sheet_bulk"),
    path("leads/new/", v.lead_new, name="lead_new"),
    path("leads/<int:pk>/", v.lead_detail, name="lead_detail"),
    path("leads/<int:pk>/edit/", v.lead_edit, name="lead_edit"),
    path("leads/<int:pk>/note/", v.lead_note, name="lead_note"),
    path("leads/<int:pk>/status/", v.lead_status, name="lead_status"),
    path("leads/<int:pk>/convert/", v.lead_convert, name="lead_convert"),
    # students & enrolments
    path("students/", v.student_list, name="student_list"),
    path("students/new/", v.student_new, name="student_new"),
    path("students/<int:pk>/", v.student_detail, name="student_detail"),
    path("students/<int:pk>/edit/", v.student_edit, name="student_edit"),
    path("students/<int:student_pk>/enrol/", v.enrollment_new, name="enrollment_new"),
    path("enrolments/<int:pk>/", v.enrollment_detail, name="enrollment_detail"),
    path("enrolments/<int:pk>/edit/", v.enrollment_edit, name="enrollment_edit"),
    path("enrolments/<int:pk>/plan/", v.installment_plan, name="installment_plan"),
    path("enrolments/<int:pk>/payment/", v.payment_new, name="payment_new"),
    path("enrolments/<int:pk>/bill/", v.enrollment_bill, name="enrollment_bill"),
    path("students/<int:pk>/bill/", v.student_bill, name="student_bill"),
    path("enrolments/<int:pk>/remind/", v.enrollment_remind, name="enrollment_remind"),
    path("payments/<int:pk>/receipt/", v.receipt, name="receipt"),
    path("payments/<int:pk>/void/", v.payment_void, name="payment_void"),
    path("fees/today/", vx.fees_today, name="fees_today"),
    path("attendance/", vx.attendance, name="attendance"),
    path("certificates/", vx.certificate_list, name="certificate_list"),
    path("certificates/issue/<int:pk>/", vx.certificate_issue, name="certificate_issue"),
    path("certificates/<int:pk>.pdf", vx.certificate_pdf, name="certificate_pdf"),
    path("reports/conversion/", vx.conversion, name="conversion"),
    # fees & messages
    path("fees/pending/", v.pending_fees, name="pending_fees"),
    path("fees/send-reminders/", v.run_reminders, name="run_reminders"),
    path("messages/", v.message_list, name="message_list"),
    path("messages/compose/", vm.message_compose, name="message_compose"),
    path("messages/send/", vm.message_send, name="message_send"),
    path("messages/campaign/<str:cid>/", vm.message_campaign, name="message_campaign"),
    path("messages/numbers/", vm.sender_list, name="sender_list"),
    path("messages/numbers/new/", vm.sender_new, name="sender_new"),
    path("messages/numbers/<int:pk>/edit/", vm.sender_edit, name="sender_edit"),
    path("messages/templates/", vm.template_list, name="template_list"),
    path("messages/templates/new/", vm.template_new, name="template_new"),
    path("messages/templates/<int:pk>/edit/", vm.template_edit, name="template_edit"),
    path("wa/log/<int:pk>/", vm.wa_log_open, name="wa_log_open"),
    path("wa/log/<int:pk>/skip/", vm.wa_log_skip, name="wa_log_skip"),
    path("wa/<str:kind>/<int:pk>/", vm.wa_open, name="wa_open"),
    # spreadsheet import (owner)
    path("import/", vi.import_index, name="import_index"),
    path("import/<int:pk>/", vi.import_preview, name="import_preview"),
    path("import/<int:pk>/run/", vi.import_run, name="import_run"),
    path("import/<int:pk>/undo/", vi.import_undo, name="import_undo"),
    path("import/<int:pk>/discard/", vi.import_discard, name="import_discard"),
    # finance
    path("finance/", v.finance, name="finance"),
    path("finance/expenses/new/", v.expense_new, name="expense_new"),
    path("finance/expenses/<int:pk>/edit/", v.expense_edit, name="expense_edit"),
    path("finance/export/payments.csv", v.export_payments, name="export_payments"),
    path("finance/export/expenses.csv", v.export_expenses, name="export_expenses"),
    path("finance/export/pending.csv", v.export_pending, name="export_pending"),
    # audit
    path("audit/", v.audit_list, name="audit_list"),
    # voice
    path("voice/", v.voice_page, name="voice"),
    path("voice/parse/", v.voice_parse, name="voice_parse"),
    path("voice/confirm/", v.voice_confirm, name="voice_confirm"),
    # integrations
    path("api/leads/", v.api_lead, name="api_lead"),
    path("webhooks/whatsapp/", v.whatsapp_webhook, name="whatsapp_webhook"),
]
