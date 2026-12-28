import csv
import io
import re
import secrets
import string
from datetime import date, datetime

from django import forms

from apps.academic_structure.models import AcademicYear, Section

from .models import EmployeeProfile, Role, StudentProfile, User

WIDGET_TYPES = (
    forms.TextInput,
    forms.Select,
    forms.Textarea,
    forms.NumberInput,
    forms.EmailInput,
    forms.DateInput,
    forms.PasswordInput,
)


def apply_form_control(fields):
    for field in fields.values():
        if isinstance(field.widget, WIDGET_TYPES):
            field.widget.attrs["class"] = "form-control"


def generate_password(length=12):
    alphabet = string.ascii_letters + string.digits + "!@#$%"
    return "".join(secrets.choice(alphabet) for _ in range(length))


class EmployeeAccountForm(forms.ModelForm):
    email = forms.EmailField(label="Email Address")
    initial_password = forms.CharField(
        label="Initial Password",
        required=False,
        widget=forms.PasswordInput(render_value=True),
        help_text="Leave blank to auto-generate a password.",
    )
    grant_staff_access = forms.BooleanField(
        label="Staff access (Django admin)",
        required=False,
    )
    role = forms.ModelChoiceField(
        queryset=Role.objects.none(),
        label="Role",
        help_text="The dashboard this employee signs in to.",
    )

    class Meta:
        model = EmployeeProfile
        # sex/birthdate feed the Staff Demographics panel; they were left off
        # this form, so no employee record ever carried one.
        fields = ["first_name", "last_name",
                  "middle_initial", "suffix", "sex", "birthdate", "contact_number"]
        widgets = {
            "birthdate": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["role"].queryset = (
            Role.objects.exclude(code="student").order_by("code")
        )
        self.fields["role"].initial = Role.objects.filter(code="teacher").first()
        apply_form_control(self.fields)


class EmployeeAccountUpdateForm(forms.ModelForm):
    email = forms.EmailField(label="Email Address")

    class Meta:
        model = EmployeeProfile
        fields = ["first_name", "last_name",
                  "middle_initial", "suffix", "sex", "birthdate", "contact_number"]
        widgets = {
            "birthdate": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self.fields)


class StudentAccountForm(forms.ModelForm):
    email = forms.EmailField(
        label="Email Address",
        required=False,
        help_text="Leave blank to auto-generate (lrn@student.sanvicente.edu.ph).",
    )
    initial_password = forms.CharField(
        label="Initial Password",
        required=False,
        widget=forms.PasswordInput(render_value=True),
        help_text="Leave blank to auto-generate a password.",
    )
    section = forms.ModelChoiceField(
        queryset=Section.objects.none(),
        required=False,
        label="Section (enroll in active year)",
    )

    class Meta:
        model = StudentProfile
        fields = ["lrn", "first_name", "last_name", "middle_initial",
                  "suffix", "birthdate", "sex", "contact_number", "address",
                  "guardian_name", "guardian_email", "guardian_contact_number"]
        widgets = {
            "birthdate": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self.fields)
        active_year = AcademicYear.objects.filter(
            status=AcademicYear.STATUS_ACTIVE
        ).first()
        if active_year:
            self.fields["section"].queryset = Section.objects.filter(
                status=Section.STATUS_ACTIVE,
                academic_year=active_year,
            )


class StudentRecordUpdateForm(forms.ModelForm):
    email = forms.EmailField(label="Email Address")
    status = forms.ChoiceField(choices=User.Status.choices, label="Account Status")

    class Meta:
        model = StudentProfile
        fields = ["lrn", "first_name", "last_name", "middle_initial",
                  "suffix", "birthdate", "sex", "contact_number", "address",
                  "guardian_name", "guardian_email", "guardian_contact_number"]
        widgets = {
            "birthdate": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self.fields)


class UserAccountUpdateForm(forms.Form):
    """Generic account editor keyed on a User, used by the View/Update User
    Account screen. Covers both employee and student logins so an administrator
    can change an email address or flip an account's status from one place."""

    email = forms.EmailField(label="Email Address")
    status = forms.ChoiceField(choices=User.Status.choices, label="Account Status")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self.fields)


class StudentRecordsImportForm(forms.Form):
    CSV_COLUMNS = [
        "lrn", "first_name", "last_name", "middle_initial", "suffix",
        "birthdate", "sex", "email", "contact_number", "address",
        "guardian_name", "guardian_email", "guardian_contact_number",
    ]
    academic_year = forms.ModelChoiceField(
        queryset=AcademicYear.objects.filter(status=AcademicYear.STATUS_ACTIVE),
        label="Academic Year",
    )
    section = forms.ModelChoiceField(queryset=Section.objects.none(), label="Section")
    csv_file = forms.FileField(
        label="Excel or CSV File",
        help_text="Upload a .xlsx or .csv file using the template format.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self.fields)
        active_year = AcademicYear.objects.filter(status=AcademicYear.STATUS_ACTIVE).first()
        if active_year:
            self.fields["section"].queryset = Section.objects.filter(
                status=Section.STATUS_ACTIVE,
                academic_year=active_year,
            )


class VCStudentsImportForm(forms.Form):
    csv_file = forms.FileField(
        label="CSV File",
        help_text="Columns: lrn OR email (one per row).",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self.fields)


def parse_csv_rows(uploaded):
    """Return a list of dict rows from an uploaded CSV, or None on error."""
    try:
        name = str(getattr(uploaded, "name", "") or "").lower()
        if name and not name.endswith(".csv"):
            return None
        if getattr(uploaded, "size", 0) and uploaded.size > 10 * 1024 * 1024:
            return None
        text_stream = io.TextIOWrapper(uploaded.file, encoding="utf-8-sig")
        reader = csv.DictReader(text_stream)
        rows = []
        for row in reader:
            normalised = {}
            for key, value in (row or {}).items():
                if key is None:
                    continue
                normal_key = re.sub(r"[^a-z0-9]+", "_", str(key).strip().lower()).strip("_")
                normalised[normal_key] = "" if value is None else str(value).strip()
            if any(normalised.values()):
                rows.append(normalised)
        return rows if rows else None
    except Exception:
        return None


def parse_student_import_rows(uploaded):
    """Parse student import rows from a CSV or XLSX upload."""
    try:
        name = str(getattr(uploaded, "name", "") or "").lower()
        if getattr(uploaded, "size", 0) and uploaded.size > 10 * 1024 * 1024:
            return None
        if name.endswith(".csv"):
            text_stream = io.TextIOWrapper(uploaded.file, encoding="utf-8-sig")
            reader = csv.DictReader(text_stream)
            source_rows = list(reader)
            headers = reader.fieldnames or []
        elif name.endswith(".xlsx"):
            import openpyxl

            uploaded.file.seek(0)
            workbook = openpyxl.load_workbook(io.BytesIO(uploaded.file.read()), read_only=True, data_only=True)
            worksheet = workbook.active
            values = list(worksheet.iter_rows(values_only=True))
            if not values:
                return None
            headers = ["" if value is None else str(value).strip() for value in values[0]]
            source_rows = [
                dict(zip(headers, row))
                for row in values[1:]
            ]
            workbook.close()
        else:
            return None

        rows = []
        for source_row in source_rows:
            normalised = {}
            for key, value in (source_row or {}).items():
                if key is None:
                    continue
                normal_key = re.sub(r"[^a-z0-9]+", "_", str(key).strip().lower()).strip("_")
                if isinstance(value, (datetime, date)):
                    normalised[normal_key] = value.strftime("%Y-%m-%d")
                else:
                    normalised[normal_key] = "" if value is None else str(value).strip()
            if any(normalised.values()):
                rows.append(normalised)
        return rows if rows else None
    except Exception:
        return None


class ChangePasswordForm(forms.Form):
    """User changes their own password (enforced against PasswordPolicy)."""
    current_password = forms.CharField(
        label="Current Password", widget=forms.PasswordInput
    )
    new_password = forms.CharField(
        label="New Password", widget=forms.PasswordInput
    )
    confirm_password = forms.CharField(
        label="Confirm New Password", widget=forms.PasswordInput
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self.fields)

    def clean(self):
        cleaned = super().clean()
        new_password = cleaned.get("new_password") or ""
        if cleaned.get("new_password") != cleaned.get("confirm_password"):
            self.add_error("confirm_password", "Passwords do not match.")
        if new_password and len(new_password) < 8:
            self.add_error("new_password", "Password must be at least 8 characters.")
        return cleaned


class AdminResetPasswordForm(forms.Form):
    """Administrator sets a password for a user who cannot use the emailed reset.

    Rendered as a plain text field rather than a password input on purpose:
    the administrator has to read the value out to the user (or write it on a
    slip), so hiding it behind dots just guarantees transcription mistakes. The
    page masks it behind a "reveal" toggle for the shoulder-surfing case.

    Full policy validation happens in
    ``apps.accounts.account_admin.issue_temporary_password`` so the HTML form
    and the JSON endpoint reject exactly the same passwords.
    """
    new_password = forms.CharField(
        label="Temporary Password",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
        max_length=128,
        help_text=(
            "Hand this to the user. They will be forced to choose their own "
            "password the next time they sign in, so this one stops working "
            "for them straight after."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self.fields)


class RoleAssignmentForm(forms.Form):
    user = forms.ModelChoiceField(queryset=User.objects.none(), label="User")
    role = forms.ModelChoiceField(queryset=Role.objects.none(), label="Role")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self.fields)
        self.fields["user"].queryset = User.objects.filter(
            status=User.Status.ACTIVE
        ).order_by("email")
        self.fields["role"].queryset = Role.objects.all().order_by("code")
