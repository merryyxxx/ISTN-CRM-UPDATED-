import uuid
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, models, transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from config.crypto import normalize_phone, phone_index
from config.fields import EncryptedCharField, EncryptedTextField

User = settings.AUTH_USER_MODEL
MONEY = dict(max_digits=12, decimal_places=2)
ZERO = Decimal("0.00")


class Timestamped(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class PhoneMixin(models.Model):
    """Encrypted phone + blind index for exact lookups."""
    phone = EncryptedCharField(max_length=300, blank=True, default="")
    phone_idx = models.CharField(max_length=64, db_index=True, editable=False, blank=True)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        self.phone = normalize_phone(self.phone)
        self.phone_idx = phone_index(self.phone)
        super().save(*args, **kwargs)

    @property
    def phone_display(self):
        return f"+{self.phone}" if self.phone else ""


# ---------------------------------------------------------------- catalogue
class Course(Timestamped):
    name = models.CharField(max_length=120, unique=True)
    default_fee = models.DecimalField(default=ZERO, **MONEY)
    duration = models.CharField(max_length=60, blank=True, help_text="e.g. 2.5 months")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Batch(Timestamped):
    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name="batches")
    name = models.CharField(max_length=80, help_text="e.g. Morning – Dec 2026")
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    schedule = models.CharField(max_length=120, blank=True, help_text="e.g. Sun–Fri 7:00–8:30 AM")
    instructor = models.CharField(max_length=120, blank=True)
    is_open = models.BooleanField(default=True, help_text="Open for new enrolments")

    class Meta:
        ordering = ["-start_date", "name"]
        verbose_name_plural = "batches"

    def __str__(self):
        return f"{self.course.name} – {self.name}"


# --------------------------------------------------------------------- leads
class LeadSheet(Timestamped):
    """A tab in the leads spreadsheet, usually one per course."""
    name = models.CharField(max_length=60, unique=True)
    course = models.ForeignKey(Course, null=True, blank=True, on_delete=models.SET_NULL, related_name="sheets",
                               help_text="New rows in this sheet get this course automatically")
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "name"]

    def __str__(self):
        return self.name


class Lead(PhoneMixin, Timestamped):
    class Source(models.TextChoices):
        FACEBOOK = "FACEBOOK", "Facebook"
        INSTAGRAM = "INSTAGRAM", "Instagram"
        TIKTOK = "TIKTOK", "TikTok"
        WHATSAPP = "WHATSAPP", "WhatsApp"
        WEBSITE = "WEBSITE", "Website"
        WALKIN = "WALKIN", "Walk-in"
        REFERRAL = "REFERRAL", "Referral"
        OTHER = "OTHER", "Other"

    class Status(models.TextChoices):
        NEW = "NEW", "New"
        CONTACTED = "CONTACTED", "Contacted"
        COUNSELLED = "COUNSELLED", "Counselled"
        FOLLOW_UP = "FOLLOW_UP", "Follow-up"
        ENROLLED = "ENROLLED", "Enrolled"
        LOST = "LOST", "Lost"

    name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.OTHER)
    course_interest = models.ForeignKey(Course, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW, db_index=True)
    assigned_to = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads")
    next_followup = models.DateField(null=True, blank=True)
    notes = EncryptedTextField(blank=True, default="")
    student = models.ForeignKey("Student", null=True, blank=True, on_delete=models.SET_NULL, related_name="source_leads")
    sheet = models.ForeignKey(LeadSheet, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads")
    last_contacted = models.DateTimeField(null=True, blank=True)
    whatsapp_opt_out = models.BooleanField(default=False)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name or self.phone_display or f"Lead #{self.pk}"

    @property
    def is_open(self):
        return self.status not in (self.Status.ENROLLED, self.Status.LOST)


class LeadNote(models.Model):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="log")
    text = EncryptedTextField()
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


# ------------------------------------------------------------------ students
class Student(PhoneMixin, Timestamped):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        COMPLETED = "COMPLETED", "Completed"
        DROPPED = "DROPPED", "Dropped"

    full_name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    guardian_name = models.CharField(max_length=150, blank=True)
    guardian_phone = EncryptedCharField(max_length=300, blank=True, default="")
    address = EncryptedTextField(blank=True, default="")
    id_number = EncryptedCharField(max_length=300, blank=True, default="", verbose_name="Citizenship / ID number")
    date_of_birth = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    joined_on = models.DateField(default=date.today)
    whatsapp_opt_out = models.BooleanField(default=False, help_text="Do not send WhatsApp reminders")
    notes = EncryptedTextField(blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    import_run = models.ForeignKey("ImportRun", null=True, blank=True, editable=False, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["full_name"]

    def __str__(self):
        return self.full_name

    @property
    def first_name(self):
        return (self.full_name.split() or [""])[0]


class EnrollmentQuerySet(models.QuerySet):
    def with_balance(self):
        net = ExpressionWrapper(F("total_fee") - F("discount"), output_field=DecimalField(**MONEY))
        paid = Coalesce(
            Sum("payments__amount", filter=Q(payments__is_void=False)),
            Value(ZERO), output_field=DecimalField(**MONEY),
        )
        return self.annotate(net_fee_db=net, paid_db=paid).annotate(
            balance_db=ExpressionWrapper(F("net_fee_db") - F("paid_db"), output_field=DecimalField(**MONEY))
        )


class Enrollment(Timestamped):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        COMPLETED = "COMPLETED", "Completed"
        DROPPED = "DROPPED", "Dropped"

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="enrollments")
    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name="enrollments")
    batch = models.ForeignKey(Batch, null=True, blank=True, on_delete=models.SET_NULL, related_name="enrollments")
    enrolled_on = models.DateField(default=date.today)
    total_fee = models.DecimalField(**MONEY)
    discount = models.DecimalField(default=ZERO, **MONEY)
    due_date = models.DateField(null=True, blank=True,
                                help_text="Final due date when there is no installment plan")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    import_run = models.ForeignKey("ImportRun", null=True, blank=True, editable=False, on_delete=models.SET_NULL, related_name="+")

    objects = EnrollmentQuerySet.as_manager()

    class Meta:
        ordering = ["-enrolled_on", "-id"]

    def __str__(self):
        return f"{self.student} – {self.course}"

    @property
    def net_fee(self):
        return self.total_fee - self.discount

    @property
    def paid(self):
        return self.payments.filter(is_void=False).aggregate(s=Coalesce(Sum("amount"), Value(ZERO)))["s"]

    @property
    def balance(self):
        return self.net_fee - self.paid


class Installment(models.Model):
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="installments")
    label = models.CharField(max_length=60, blank=True)
    due_date = models.DateField()
    amount = models.DecimalField(**MONEY)

    class Meta:
        ordering = ["due_date", "id"]

    def __str__(self):
        return f"{self.label or 'Installment'} {self.amount} due {self.due_date}"


class Payment(Timestamped):
    class Method(models.TextChoices):
        CASH = "CASH", "Cash"
        BANK = "BANK", "Bank transfer / deposit"
        ESEWA = "ESEWA", "eSewa"
        KHALTI = "KHALTI", "Khalti"
        FONEPAY = "FONEPAY", "Fonepay QR"
        CONNECTIPS = "CONNECTIPS", "ConnectIPS"
        CHEQUE = "CHEQUE", "Cheque"
        OTHER = "OTHER", "Other"

    enrollment = models.ForeignKey(Enrollment, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(**MONEY)
    date = models.DateField(default=date.today)
    method = models.CharField(max_length=20, choices=Method.choices, default=Method.CASH)
    reference = models.CharField(max_length=120, blank=True, help_text="Transaction / voucher number")
    receipt_no = models.CharField(max_length=30, unique=True, editable=False)
    note = models.CharField(max_length=200, blank=True)
    received_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    is_void = models.BooleanField(default=False)
    void_reason = models.CharField(max_length=200, blank=True)
    import_run = models.ForeignKey("ImportRun", null=True, blank=True, editable=False, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return f"{self.receipt_no} – {self.amount}"

    @staticmethod
    def _next_receipt_no(year):
        prefix = f"{settings.INSTITUTE_SHORT}-{year}-"
        last = Payment.objects.filter(receipt_no__startswith=prefix).order_by("-receipt_no").first()
        seq = int(last.receipt_no.rsplit("-", 1)[1]) + 1 if last else 1
        return f"{prefix}{seq:04d}"

    def save(self, *args, **kwargs):
        if self.receipt_no:
            return super().save(*args, **kwargs)
        for _ in range(5):
            self.receipt_no = self._next_receipt_no(self.date.year)
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError:
                self.receipt_no = ""
        raise IntegrityError("Could not allocate a receipt number")


# ------------------------------------------------------------------- finance
class Expense(Timestamped):
    class Category(models.TextChoices):
        RENT = "RENT", "Rent"
        SALARY = "SALARY", "Salaries"
        MARKETING = "MARKETING", "Marketing & ads"
        UTILITIES = "UTILITIES", "Utilities"
        INTERNET = "INTERNET", "Internet"
        EQUIPMENT = "EQUIPMENT", "Equipment"
        SOFTWARE = "SOFTWARE", "Software & subscriptions"
        TAX = "TAX", "Tax"
        FOOD = "FOOD", "Food & refreshments"
        REFUND = "REFUND", "Refunds"
        INSTRUCTOR = "INSTRUCTOR", "Teachers / instructors"
        OTHER = "OTHER", "Other"

    date = models.DateField(default=date.today)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.OTHER)
    amount = models.DecimalField(**MONEY)
    description = models.CharField(max_length=250)
    paid_to = models.CharField(max_length=150, blank=True)
    reference = models.CharField(max_length=120, blank=True, help_text="Bill / voucher number")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    import_run = models.ForeignKey("ImportRun", null=True, blank=True, editable=False, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-date", "-id"]


# ----------------------------------------------------------------- messaging
class SenderNumber(Timestamped):
    """One of the institute's WhatsApp numbers staff can send from."""
    class Style(models.TextChoices):
        AUTO = "AUTO", "WhatsApp app or WhatsApp Web (wa.me link)"
        WEB = "WEB", "WhatsApp Web in this browser"

    label = models.CharField(max_length=60, unique=True)
    phone = models.CharField(max_length=20, unique=True)
    link_style = models.CharField(max_length=4, choices=Style.choices, default=Style.AUTO,
                                  help_text="How chats open. Choose WhatsApp Web if you keep this number logged in on a browser profile.")
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def save(self, *args, **kwargs):
        self.phone = normalize_phone(self.phone)
        super().save(*args, **kwargs)

    @property
    def phone_display(self):
        p = self.phone
        return p[3:] if p.startswith("977") and len(p) == 13 else f"+{p}"

    def __str__(self):
        return f"{self.label} ({self.phone_display})"


class MessageLog(Timestamped):
    class Status(models.TextChoices):
        SIMULATED = "SIMULATED", "Simulated (WhatsApp not configured)"
        SENT = "SENT", "Sent"
        DELIVERED = "DELIVERED", "Delivered"
        READ = "READ", "Read"
        FAILED = "FAILED", "Failed"
        SKIPPED = "SKIPPED", "Skipped"
        QUEUED = "QUEUED", "Queued"
        OPENED = "OPENED", "Opened in WhatsApp"

    student = models.ForeignKey(Student, null=True, blank=True, on_delete=models.SET_NULL, related_name="messages")
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.SET_NULL, related_name="messages")
    campaign = models.CharField(max_length=40, blank=True, db_index=True)
    sender = models.ForeignKey(SenderNumber, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    enrollment = models.ForeignKey(Enrollment, null=True, blank=True, on_delete=models.SET_NULL, related_name="messages")
    to_phone_masked = models.CharField(max_length=30, blank=True)
    kind = models.CharField(max_length=30, default="FEE_REMINDER")
    template = models.CharField(max_length=80, blank=True)
    body_preview = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SENT)
    provider_id = models.CharField(max_length=120, blank=True, db_index=True)
    error = models.TextField(blank=True)
    dedupe_key = models.CharField(max_length=60, blank=True, db_index=True)
    sent_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]


# --------------------------------------------------------------------- audit
class AuditLog(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    username = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=20, db_index=True)
    model = models.CharField(max_length=60, blank=True)
    object_id = models.CharField(max_length=40, blank=True)
    object_repr = models.CharField(max_length=200, blank=True)
    detail = models.CharField(max_length=500, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class VoiceCommand(models.Model):
    class Status(models.TextChoices):
        PREVIEW = "PREVIEW", "Waiting for confirmation"
        DONE = "DONE", "Done"
        FAILED = "FAILED", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    transcript = EncryptedTextField()
    parsed = EncryptedTextField(blank=True, default="")
    action = models.CharField(max_length=30, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PREVIEW)
    result = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class MessageTemplate(Timestamped):
    """Reusable WhatsApp wording with {placeholders}: name, full_name, course, institute, amount, due_date, balance."""
    class Kind(models.TextChoices):
        FOLLOWUP = "FOLLOWUP", "Lead follow-up"
        GENERAL = "GENERAL", "General announcement"
        FEE = "FEE", "Fee reminder"

    name = models.CharField(max_length=80, unique=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.FOLLOWUP)
    body = models.TextField(help_text="Use {name}, {course}, {institute}, {amount}, {due_date}, {balance}")
    api_template = models.CharField(
        max_length=80, blank=True, verbose_name="Approved WhatsApp API template name",
        help_text="Only for sending through the WhatsApp API (bulk). Leave blank to use the click-to-chat queue.")
    api_params = models.CharField(
        max_length=120, blank=True, verbose_name="API parameters in order",
        help_text="Placeholder names matching {{1}}, {{2}}... of the approved template, e.g. name,course")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["kind", "name"]

    def __str__(self):
        return self.name


class ImportRun(models.Model):
    class Status(models.TextChoices):
        PREVIEW = "PREVIEW", "Previewed"
        DONE = "DONE", "Imported"
        ROLLED_BACK = "ROLLED_BACK", "Undone"

    created_at = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    filename = models.CharField(max_length=200)
    sha256 = models.CharField(max_length=64, db_index=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PREVIEW)
    first_block_date = models.DateField(null=True, blank=True)
    raw = EncryptedTextField(blank=True, default="")      # uploaded file text, wiped after import
    report = EncryptedTextField(blank=True, default="")   # JSON summary (contains names)

    class Meta:
        ordering = ["-created_at"]


# ------------------------------------------------- attendance & certificates
class Attendance(models.Model):
    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="attendance")
    date = models.DateField()
    present = models.BooleanField(default=False)

    class Meta:
        ordering = ["-date"]
        constraints = [models.UniqueConstraint(fields=["enrollment", "date"], name="one_mark_per_day")]


class Certificate(models.Model):
    enrollment = models.OneToOneField(Enrollment, on_delete=models.PROTECT, related_name="certificate")
    number = models.CharField(max_length=30, unique=True)
    issued_on = models.DateField(default=date.today)
