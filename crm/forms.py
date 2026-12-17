from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model

from .models import Batch, Course, Enrollment, Expense, Lead, Payment, Student

User = get_user_model()
DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class StyledForm(forms.Form):
    pass


class LeadForm(forms.ModelForm):
    class Meta:
        model = Lead
        fields = ["name", "phone", "email", "source", "course_interest", "status", "assigned_to",
                  "next_followup", "notes"]
        widgets = {"next_followup": DATE, "notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["course_interest"].queryset = Course.objects.filter(is_active=True)
        self.fields["assigned_to"].queryset = User.objects.filter(is_active=True)
        self.fields["phone"].help_text = "Nepal mobiles can be typed as 98XXXXXXXX"
        self.fields["phone"].required = True

    def clean_phone(self):
        from config.crypto import normalize_phone
        p = normalize_phone(self.cleaned_data["phone"])
        if not (10 <= len(p) <= 15):
            raise forms.ValidationError("Enter a valid phone number.")
        return p


class LeadNoteForm(forms.Form):
    text = forms.CharField(label="Add a note", widget=forms.Textarea(attrs={"rows": 2}), max_length=1000)
    next_followup = forms.DateField(label="Next follow-up", required=False, widget=DATE)


class StudentForm(forms.ModelForm):
    class Meta:
        model = Student
        fields = ["full_name", "phone", "email", "guardian_name", "guardian_phone", "address",
                  "id_number", "date_of_birth", "joined_on", "status", "whatsapp_opt_out", "notes"]
        widgets = {"date_of_birth": DATE, "joined_on": DATE,
                   "address": forms.Textarea(attrs={"rows": 2}), "notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["phone"].required = True

    def clean_phone(self):
        from config.crypto import normalize_phone
        p = normalize_phone(self.cleaned_data["phone"])
        if not (10 <= len(p) <= 15):
            raise forms.ValidationError("Enter a valid phone number.")
        return p


class EnrollmentForm(forms.ModelForm):
    class Meta:
        model = Enrollment
        fields = ["course", "batch", "enrolled_on", "total_fee", "discount", "due_date", "status"]
        widgets = {"enrolled_on": DATE, "due_date": DATE}

    def __init__(self, *a, student=None, **kw):
        super().__init__(*a, **kw)
        self.student = student or (self.instance.student if self.instance.pk else None)
        self.fields["course"].queryset = Course.objects.filter(is_active=True) if not self.instance.pk else Course.objects.all()
        self.fields["batch"].queryset = Batch.objects.select_related("course").filter(is_open=True) \
            if not self.instance.pk else Batch.objects.select_related("course")
        self.fields["batch"].required = False
        self.fields["total_fee"].help_text = "Filled from the course fee. Change it if this student has a special fee."
        self.fields["due_date"].help_text = "Only needed if you will not create an installment plan."

    def clean(self):
        data = super().clean()
        fee, disc = data.get("total_fee"), data.get("discount") or Decimal("0")
        if fee is not None and (fee < 0 or disc < 0 or disc > fee):
            raise forms.ValidationError("Discount cannot be more than the fee.")
        course, batch = data.get("course"), data.get("batch")
        if course and batch and batch.course_id != course.id:
            self.add_error("batch", "This batch belongs to a different course.")
        if not self.instance.pk and self.student and course and \
                Enrollment.objects.filter(student=self.student, course=course, status="ACTIVE").exists():
            raise forms.ValidationError(f"{self.student.full_name} is already enrolled in {course.name}.")
        if self.instance.pk and fee is not None and fee - disc < self.instance.paid:
            raise forms.ValidationError("The net fee cannot be lower than what has already been paid.")
        return data


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ["amount", "date", "method", "reference", "note"]
        widgets = {"date": DATE}

    def __init__(self, *a, enrollment, **kw):
        super().__init__(*a, **kw)
        self.enrollment = enrollment
        self.fields["amount"].help_text = f"Pending balance: Rs. {enrollment.balance:,.2f}"

    def clean_amount(self):
        amt = self.cleaned_data["amount"]
        if amt <= 0:
            raise forms.ValidationError("Amount must be greater than zero.")
        if amt > self.enrollment.balance:
            raise forms.ValidationError(f"More than the pending balance (Rs. {self.enrollment.balance:,.2f}).")
        return amt


class InstallmentPlanForm(forms.Form):
    count = forms.IntegerField(label="Number of installments", min_value=1, max_value=24, initial=3)
    first_due = forms.DateField(label="First due date", widget=DATE)
    every_days = forms.IntegerField(label="Days between installments", min_value=1, max_value=365, initial=30)


class VoidForm(forms.Form):
    reason = forms.CharField(label="Reason for voiding", max_length=200)


class ExpenseForm(forms.ModelForm):
    class Meta:
        model = Expense
        fields = ["date", "category", "amount", "description", "paid_to", "reference"]
        widgets = {"date": DATE}

    def clean_amount(self):
        if self.cleaned_data["amount"] <= 0:
            raise forms.ValidationError("Amount must be greater than zero.")
        return self.cleaned_data["amount"]


from .models import LeadSheet, MessageTemplate, SenderNumber  # noqa: E402


class SheetForm(forms.ModelForm):
    class Meta:
        model = LeadSheet
        fields = ["name", "course"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["course"].queryset = Course.objects.filter(is_active=True)
        self.fields["course"].required = False
        self.fields["name"].help_text = "Shown on the tab, e.g. the course name or a campaign"


class TemplateForm(forms.ModelForm):
    class Meta:
        model = MessageTemplate
        fields = ["name", "kind", "body", "api_template", "api_params", "is_active"]
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}


class ImportForm(forms.Form):
    file = forms.FileField(label="Spreadsheet file (.csv, .tsv, .txt or .xlsx)")
    first_block_date = forms.DateField(
        label="Date to use for the first, undated sheet (“NEW ENROLLMENTS 2026”)", widget=DATE,
        help_text="That block has no month in its title, so choose the date its students and expenses should count under.")
    again = forms.BooleanField(label="This exact file was imported before; import it again anyway", required=False)


class SenderForm(forms.ModelForm):
    class Meta:
        model = SenderNumber
        fields = ["label", "phone", "link_style", "position", "is_active"]

    def clean_phone(self):
        from config.crypto import normalize_phone
        p = normalize_phone(self.cleaned_data["phone"])
        if not (10 <= len(p) <= 15):
            raise forms.ValidationError("Enter a valid phone number.")
        return p
