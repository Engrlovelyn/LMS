from django.contrib import messages
from django.db.models import Prefetch, Q
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.urls import reverse
from django.db import transaction
import csv
import io
from datetime import datetime
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from apps.academic_structure.models import AcademicYear, StudentEnrollment
from apps.virtual_classrooms.models import VirtualClassroom, VirtualClassroomEnrollment

from .account_admin import (
    AccountActionError,
    generate_temporary_password,
    issue_temporary_password,
    unlock_user_account,
)
from .decorators import has_permission, perm_required
from .ordering import order_students
from .forms import (
    EmployeeAccountForm,
    EmployeeAccountUpdateForm,
    StudentAccountForm,
    StudentRecordUpdateForm,
    StudentRecordsImportForm,
    VCStudentsImportForm,
    AdminResetPasswordForm,
    RoleAssignmentForm,
    UserAccountUpdateForm,
    generate_password,
    parse_csv_rows,
    parse_student_import_rows,
)
from .models import (
    ActivityLog,
    EmployeeProfile,
    PasswordHistory,
    Role,
    RoleAssignment,
    StudentProfile,
    User,
    _sync_user_groups,
)


def _deactivate_login_access(user):
    """Archive a user: prevent login and remove every role group."""
    user.status = User.Status.ARCHIVED
    user.save()
    user.groups.clear()


def _ensure_role_assignment(user, role_code):
    """Give a newly created account its persistent base role."""
    role = Role.objects.filter(code=role_code).first()
    if role is None:
        return None
    assignment, _ = RoleAssignment.objects.get_or_create(
        user=user, role=role, academic_year=None
    )
    return assignment


def _make_student(email, password, profile_fields, section, academic_year, request=None):
    """Create (or update) a student User + StudentProfile and enroll it.

    Returns (student, email_status) where email_status is the result dict from
    _send_verification_email ({"ok": True} if no mail was attempted or it was
    sent, {"ok": False, "message": ...} if the send failed).
    """
    profile_fields = dict(profile_fields)
    supplied_email = (email or "").strip().lower()
    lrn = str(profile_fields.pop("lrn")).strip()
    email = supplied_email or f"{lrn}@student.sanvicente.edu.ph"

    email_status = {"ok": True}
    student = StudentProfile.objects.filter(lrn=lrn).first()
    if student is None:
        if User.objects.filter(email=email).exists():
            raise ValueError("Email address is already assigned to another account")
        user = User(email=email, status=User.Status.PENDING_VERIFICATION)
        raw_password = password or generate_password()
        user.set_password(raw_password)
        user.password_changed_at = timezone.now()
        user.save()
        PasswordHistory.objects.create(user=user, hashed_password=user.password)
        student = StudentProfile(user=user, lrn=lrn, **profile_fields)
        student.save()
        _ensure_role_assignment(user, "student")
        if request is not None:
            from .views import _send_verification_email
            email_status = _send_verification_email(user, request, password=raw_password)
        ActivityLog.objects.create(
            user=request.user if request else None,
            action="student_account_created",
            related_entity_type="User",
            related_entity_id=user.pk,
        )
    else:
        for field, value in profile_fields.items():
            setattr(student, field, value)
        if supplied_email:
            conflicting = User.objects.filter(email=supplied_email).exclude(pk=student.user_id).exists()
            if conflicting:
                raise ValueError("Email address is already assigned to another account")
            if student.user.email != supplied_email:
                student.user.email = supplied_email
                student.user.save(update_fields=["email"])
        student.save()

    if section is not None and academic_year is not None:
        enrollment, _ = StudentEnrollment.objects.get_or_create(
            student=student,
            academic_year=academic_year,
            defaults={"section": section, "status": StudentEnrollment.STATUS_ENROLLED},
        )
        if (
            enrollment.section_id != section.pk
            or enrollment.status != StudentEnrollment.STATUS_ENROLLED
        ):
            enrollment.section = section
            enrollment.status = StudentEnrollment.STATUS_ENROLLED
            enrollment.archived_at = None
            enrollment.save(update_fields=["section", "status", "archived_at"])
    return student, email_status


@perm_required("view_employee_account")
def employee_account_list(request):
    q = request.GET.get("q", "").strip()
    employees = EmployeeProfile.objects.select_related("user")
    if q:
        employees = employees.filter(
            Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(middle_initial__icontains=q)
            | Q(user__email__icontains=q)
        )
    employees = employees.order_by("last_name", "first_name")
    context = {
        "employees": employees,
        "total_employees": employees.count(),
        "active_employees": employees.filter(
            user__status=User.Status.ACTIVE
        ).count(),
        "q": q,
    }
    return render(request, "accounts/employee_account_list.html", context)


@perm_required("create_employee_account")
def employee_account_add(request):
    form = EmployeeAccountForm(request.POST or None)
    generated_password = None
    created_email = ""
    email_error = None
    if request.method == "POST":
        form = EmployeeAccountForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data["email"].strip().lower()
            initial_password = form.cleaned_data["initial_password"] or generate_password()
            if User.objects.filter(email=email).exists():
                form.add_error("email", "A user with this email already exists.")
            else:
                user = User(email=email, status=User.Status.PENDING_VERIFICATION)
                user.set_password(initial_password)
                user.password_changed_at = timezone.now()
                user.is_staff = form.cleaned_data.get("grant_staff_access", False)
                user.save()
                PasswordHistory.objects.create(user=user, hashed_password=user.password)
                profile = form.save(commit=False)
                profile.user = user
                profile.save()
                role = form.cleaned_data.get("role")
                _ensure_role_assignment(user, role.code if role else "teacher")
                from .views import _send_verification_email
                result = _send_verification_email(user, request, password=initial_password)
                email_error = None if result.get("ok") else result.get("message")
                ActivityLog.objects.create(
                    user=request.user, action="employee_account_created",
                    related_entity_type="User", related_entity_id=user.pk,
                )
                generated_password = initial_password
                created_email = email
                if email_error:
                    messages.warning(request, f"Account created, but the verification email was NOT sent: {email_error}")
                else:
                    messages.success(request, f"Employee account created for {email}.")
                form = EmployeeAccountForm()

    context = {
        "form": form,
        "title": "Add Employee Account",
        "generated_password": generated_password,
        "created_email": created_email,
        "email_error": email_error,
    }
    return render(request, "accounts/employee_account_form.html", context)


@perm_required("update_employee_account")
def employee_account_update(request, pk):
    profile = get_object_or_404(
        EmployeeProfile.objects.select_related("user"), pk=pk
    )
    form = EmployeeAccountUpdateForm(
        request.POST or None, instance=profile,
        initial={"email": profile.user.email},
    )
    if request.method == "POST":
        if form.is_valid():
            new_email = form.cleaned_data["email"].strip().lower()
            conflict = User.objects.filter(email=new_email).exclude(pk=profile.user_id).exists()
            if conflict:
                form.add_error("email", "A user with this email already exists.")
            else:
                profile.user.email = new_email
                profile.user.save()
                form.save()
                ActivityLog.objects.create(
                    user=request.user,
                    action="employee_account_updated",
                    related_entity_type="User",
                    related_entity_id=profile.user_id,
                )
                messages.success(request, f"Employee account updated for {profile.user.email}.")
                return redirect("accounts:employee_account_list")
    return render(
        request,
        "accounts/employee_account_form.html",
        {"form": form, "title": f"Update Employee – {profile}", "generated_password": None, "created_email": ""},
    )


@perm_required("archive_account")
def employee_account_archive(request, pk):
    profile = get_object_or_404(
        EmployeeProfile.objects.select_related("user"), pk=pk
    )
    if request.method == "POST":
        email = profile.user.email
        _deactivate_login_access(profile.user)
        ActivityLog.objects.create(
            user=request.user,
            action="employee_account_archived",
            related_entity_type="User",
            related_entity_id=profile.user_id,
        )
        messages.success(request, f"Account archived: {email}.")
    return redirect("accounts:employee_account_list")


def _account_profile(user):
    """Return the employee or student profile attached to ``user`` (or None)."""
    return (
        getattr(user, "employee_profile", None)
        or getattr(user, "student_profile", None)
    )


@perm_required("view_user_account")
def account_detail(request, pk):
    """View/Update User Account -- one screen for any login.

    Works for employees and students alike so an administrator has a single
    place to inspect a login and change its email address or status without
    having to know which of the two record lists it belongs to.
    """
    user = get_object_or_404(User, pk=pk)
    profile = _account_profile(user)
    assignments = (
        RoleAssignment.objects.filter(user=user)
        .select_related("role")
        .order_by("role__code")
    )
    form = UserAccountUpdateForm(
        request.POST or None,
        initial={"email": user.email, "status": user.status},
    )
    if request.method == "POST":
        if not has_permission(request.user, "update_user_account"):
            return JsonResponse(
                {"ok": False, "error": "You do not have permission to update this account."},
                status=403,
            )
        if form.is_valid():
            new_email = form.cleaned_data["email"].strip().lower()
            if User.objects.filter(email=new_email).exclude(pk=user.pk).exists():
                form.add_error("email", "A user with this email already exists.")
            else:
                previous_status = user.status
                user.email = new_email
                user.status = form.cleaned_data["status"]
                if (
                    user.status == User.Status.ACTIVE
                    and previous_status == User.Status.LOCKED
                ):
                    user.failed_login_attempts = 0
                    user.locked_at = None
                user.save()
                if user.status == User.Status.ARCHIVED:
                    user.groups.clear()
                ActivityLog.objects.create(
                    user=request.user,
                    action="user_account_updated",
                    related_entity_type="User",
                    related_entity_id=user.pk,
                )
                messages.success(request, f"Account updated for {user.email}.")
                return redirect("accounts:account_detail", pk=user.pk)

    context = {
        "account_user": user,
        "profile": profile,
        "profile_type": "Employee" if hasattr(user, "employee_profile") else (
            "Student" if hasattr(user, "student_profile") else "User"
        ),
        "assignments": assignments,
        "form": form,
        "can_update": has_permission(request.user, "update_user_account"),
        "can_reactivate": has_permission(request.user, "reactivate_account"),
    }
    return render(request, "accounts/account_detail.html", context)


@perm_required("reactivate_account")
def account_reactivate(request, pk):
    """Bring an archived account back: clear the archive and restore its role.

    Archiving clears the user's role groups (see ``_deactivate_login_access``),
    so reactivating has to re-run the group sync from the surviving
    RoleAssignment rows rather than only flipping the status flag.
    """
    user = get_object_or_404(User, pk=pk)
    if request.method == "POST":
        user.status = User.Status.ACTIVE
        user.failed_login_attempts = 0
        user.locked_at = None
        user.save()
        _sync_user_groups(user)
        ActivityLog.objects.create(
            user=request.user,
            action="user_account_reactivated",
            related_entity_type="User",
            related_entity_id=user.pk,
        )
        messages.success(request, f"Account reactivated: {user.email}.")
        return redirect(_account_recovery_return_url(user))
    return render(
        request,
        "accounts/account_reactivate.html",
        {"account_user": user},
    )


@perm_required("view_student_record")
def student_record_list(request):
    q = request.GET.get("q", "").strip()
    account_filter = request.GET.get("account", "").strip().lower()
    students = order_students(
        StudentProfile.objects.select_related(
            "user", "user__employee_profile"
        ).prefetch_related(
            Prefetch(
                "enrollments",
                queryset=StudentEnrollment.objects.filter(
                    status=StudentEnrollment.STATUS_ENROLLED
                )
                .select_related("section", "section__academic_year", "academic_year")
                .order_by("-academic_year__start_date"),
                to_attr="current_enrollments",
            )
        )
    )
    if q:
        students = students.filter(
            Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(middle_initial__icontains=q)
            | Q(lrn__icontains=q)
            | Q(user__email__icontains=q)
        )
    if account_filter == "generated":
        students = students.filter(user__status=User.Status.ACTIVE)
    elif account_filter == "pending":
        students = students.filter(
            user__status__in=(
                User.Status.PENDING_VERIFICATION,
                User.Status.PENDING_PASSWORD_SETUP,
            )
        )

    def current_section(student):
        enrollments = getattr(student, "current_enrollments", None)
        if enrollments is None:
            enrollments = student.enrollments.filter(
                status=StudentEnrollment.STATUS_ENROLLED
            ).select_related("section")
        for enrollment in enrollments:
            return enrollment.section
        return None

    context = {
        "students": students,
        "with_section": [current_section(s) for s in students],
        "total_students": students.count(),
        "total_enrolled": StudentEnrollment.objects.filter(
            status=StudentEnrollment.STATUS_ENROLLED
        ).count(),
        "q": q,
        "account_filter": account_filter,
    }
    return render(request, "accounts/student_record_list.html", context)


@perm_required("create_student_profile_account")
def student_record_add(request):
    form = StudentAccountForm(request.POST or None)
    generated_password = None
    if request.method == "POST":
        form = StudentAccountForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            profile_fields = {
                "lrn": data["lrn"],
                "first_name": data["first_name"],
                "last_name": data["last_name"],
                "middle_initial": data.get("middle_initial", ""),
                "suffix": data.get("suffix", ""),
                "birthdate": data["birthdate"],
                "sex": data.get("sex", ""),
                "contact_number": data.get("contact_number", ""),
                "address": data.get("address", ""),
                "guardian_name": data.get("guardian_name", ""),
                "guardian_email": data.get("guardian_email", ""),
                "guardian_contact_number": data.get("guardian_contact_number", ""),
            }
            email = data.get("email")
            if data["initial_password"]:
                generated_password = data["initial_password"]
            else:
                generated_password = generate_password()
            student, email_status = _make_student(
                email,
                generated_password,
                profile_fields,
                data.get("section"),
                AcademicYear.objects.filter(status=AcademicYear.STATUS_ACTIVE).first(),
                request=request,
            )
            created_email = student.user.email
            email_error = None if email_status.get("ok") else email_status.get("message")
            if email_error:
                messages.warning(request, f"Student account created, but the verification email was NOT sent: {email_error}")
            else:
                messages.success(request, f"Student account created for {created_email}.")
            form = StudentAccountForm()
            return render(
                request,
                "accounts/student_account_form.html",
                {
                    "form": form,
                    "title": "Add Student Account",
                    "generated_password": generated_password,
                    "created_email": created_email,
                    "email_error": email_error,
                },
            )

    context = {
        "form": form,
        "title": "Add Student Account",
        "generated_password": generated_password,
        "created_email": "",
        "email_error": None,
    }
    return render(request, "accounts/student_account_form.html", context)


@perm_required("generate_student_account")
def student_record_generate(request):
    form = StudentAccountForm(request.POST or None)
    generated_password = None
    if request.method == "POST":
        form = StudentAccountForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            profile_fields = {
                "lrn": data["lrn"],
                "first_name": data["first_name"],
                "last_name": data["last_name"],
                "middle_initial": data.get("middle_initial", ""),
                "suffix": data.get("suffix", ""),
                "birthdate": data["birthdate"],
                "sex": data.get("sex", ""),
                "contact_number": data.get("contact_number", ""),
                "address": data.get("address", ""),
                "guardian_name": data.get("guardian_name", ""),
                "guardian_email": data.get("guardian_email", ""),
                "guardian_contact_number": data.get("guardian_contact_number", ""),
            }
            email = data.get("email")
            generated_password = data["initial_password"] or generate_password()
            student, email_status = _make_student(
                email,
                generated_password,
                profile_fields,
                data.get("section"),
                AcademicYear.objects.filter(status=AcademicYear.STATUS_ACTIVE).first(),
                request=request,
            )
            created_email = student.user.email
            email_error = None if email_status.get("ok") else email_status.get("message")
            if email_error:
                messages.warning(request, f"Generated student account, but the verification email was NOT sent: {email_error}")
            else:
                messages.success(request, f"Generated student account for {created_email}.")
            form = StudentAccountForm()
            return render(
                request,
                "accounts/student_account_form.html",
                {
                    "form": form,
                    "title": "Generate Student Account",
                    "generated_password": generated_password,
                    "created_email": created_email,
                    "email_error": email_error,
                },
            )

    return render(
        request,
        "accounts/student_account_form.html",
        {
            "form": form,
            "title": "Generate Student Account",
            "generated_password": generated_password,
            "created_email": "",
            "email_error": None,
        },
    )


@perm_required("update_student_record")
def student_record_update(request, pk):
    student = get_object_or_404(
        StudentProfile.objects.select_related("user"), pk=pk
    )
    form = StudentRecordUpdateForm(
        request.POST or None,
        instance=student,
        initial={
            "email": student.user.email,
            "status": student.user.status,
        },
    )
    if request.method == "POST":
        if form.is_valid():
            new_email = form.cleaned_data["email"].strip().lower()
            conflict = User.objects.filter(email=new_email).exclude(pk=student.user_id).exists()
            if conflict:
                form.add_error("email", "A user with this email already exists.")
            else:
                previous_status = student.user.status
                new_status = form.cleaned_data["status"]
                student.user.email = new_email
                student.user.status = new_status
                # Flipping the dropdown back to "Active" is how a registrar used
                # to clear a lockout. Without zeroing the counter and the lock
                # timestamp the account looked recovered but still carried the
                # state the lock was recorded with.
                if new_status == User.Status.ACTIVE and previous_status == User.Status.LOCKED:
                    student.user.failed_login_attempts = 0
                    student.user.locked_at = None
                student.user.save()
                form.save()
                if form.cleaned_data["status"] == User.Status.ARCHIVED:
                    student.user.groups.clear()
                ActivityLog.objects.create(
                    user=request.user,
                    action="student_record_updated",
                    related_entity_type="User",
                    related_entity_id=student.user_id,
                )
                messages.success(request, f"Student record updated for {student.user.email}.")
                return redirect("accounts:student_record_list")
    return render(
        request,
        "accounts/student_account_form.html",
        {
            "form": form,
            "title": f"Update Student – {student}",
            "generated_password": None,
            "created_email": "",
        },
    )


@perm_required("archive_student_record")
def student_record_archive(request, pk):
    student = get_object_or_404(
        StudentProfile.objects.select_related("user"), pk=pk
    )
    if request.method == "POST":
        email = student.user.email
        _deactivate_login_access(student.user)
        student.enrollments.filter(status=StudentEnrollment.STATUS_ENROLLED).update(
            status=StudentEnrollment.STATUS_ARCHIVED,
        )
        ActivityLog.objects.create(
            user=request.user,
            action="student_record_archived",
            related_entity_type="User",
            related_entity_id=student.user_id,
        )
        messages.success(request, f"Student record archived: {email}.")
    return redirect("accounts:student_record_list")


@perm_required("bulk_import_student_records")
def student_records_import(request):
    form = StudentRecordsImportForm(request.POST or None, request.FILES or None)
    report = None
    if request.method == "POST":
        form = StudentRecordsImportForm(request.POST, request.FILES)
        if request.POST.get("action") == "confirm":
            form.fields["csv_file"].required = False
        if form.is_valid():
            academic_year = form.cleaned_data["academic_year"]
            section = form.cleaned_data["section"]

            if request.POST.get("action") == "confirm":
                pending = request.session.pop("student_import_pending", None)
                if not pending or pending.get("academic_year_id") != academic_year.pk or pending.get("section_id") != section.pk:
                    form.add_error(None, "The import preview expired or changed. Validate the file again.")
                else:
                    valid_rows = pending.get("valid_rows", [])
                    rejected_rows = list(pending.get("rejected_rows", []))
                    created, email_failed = 0, 0
                    seen_lrns, seen_emails = set(), set()

                    with transaction.atomic():
                        for row in valid_rows:
                            lrn = row["lrn"]
                            email = row["email"]
                            if lrn in seen_lrns or StudentProfile.objects.filter(lrn=lrn).exists():
                                rejected_rows.append({"row": row.get("row"), "reason": "Duplicate LRN"})
                                continue
                            if email and (email in seen_emails or User.objects.filter(email=email).exists()):
                                rejected_rows.append({"row": row.get("row"), "reason": "Duplicate email"})
                                continue
                            try:
                                _, email_status = _make_student(
                                    email,
                                    None,
                                    row["profile_fields"],
                                    section,
                                    academic_year,
                                    request=request,
                                )
                                seen_lrns.add(lrn)
                                if email:
                                    seen_emails.add(email)
                                created += 1
                                if not email_status.get("ok"):
                                    email_failed += 1
                            except Exception as exc:
                                rejected_rows.append({"row": row.get("row"), "reason": str(exc)})

                    request.session["student_import_rejected"] = rejected_rows
                    report = {
                        "created": created,
                        "valid_preview": len(valid_rows),
                        "invalid": len(rejected_rows),
                        "rejected_rows": rejected_rows,
                        "email_failed": email_failed,
                        "confirmed": True,
                    }
                    ActivityLog.objects.create(
                        user=request.user,
                        action="bulk_student_import",
                        related_entity_type="StudentProfile",
                        related_entity_id=None,
                    )
                    if created:
                        messages.success(request, f"Imported {created} student account(s).")
                    if email_failed:
                        messages.warning(request, f"{email_failed} activation email(s) failed to send.")
            else:
                rows = parse_student_import_rows(form.cleaned_data["csv_file"])
                if not rows:
                    form.add_error("csv_file", "The file is empty or is not a valid .xlsx or .csv file.")
                else:
                    valid_rows, rejected_rows = [], []
                    seen_lrns, seen_emails = set(), set()
                    for idx, row in enumerate(rows, start=2):
                        lrn = str(row.get("lrn") or "").strip()
                        first = str(row.get("first_name") or "").strip()
                        last = str(row.get("last_name") or "").strip()
                        reasons = []
                        if not lrn or not first or not last:
                            reasons.append("missing lrn/first_name/last_name")
                        if lrn and (len(lrn) != 12 or not lrn.isdigit()):
                            reasons.append("invalid LRN")
                        if lrn in seen_lrns or StudentProfile.objects.filter(lrn=lrn).exists():
                            reasons.append("duplicate LRN")

                        email = str(row.get("email") or "").strip().lower()
                        if email:
                            try:
                                validate_email(email)
                            except ValidationError:
                                reasons.append("invalid email")
                            if email in seen_emails or User.objects.filter(email=email).exists():
                                reasons.append("duplicate email")

                        if reasons:
                            rejected_rows.append({"row": idx, "reason": "; ".join(reasons)})
                            continue

                        birthdate = str(row.get("birthdate") or "").strip() or "2000-01-01"
                        try:
                            datetime.strptime(birthdate, "%Y-%m-%d")
                        except ValueError:
                            rejected_rows.append({"row": idx, "reason": "invalid birthdate (use YYYY-MM-DD)"})
                            continue

                        sex_raw = str(row.get("sex") or "").strip().upper()
                        sex = {"M": "M", "1": "M", "MALE": "M", "F": "F", "2": "F", "FEMALE": "F"}.get(sex_raw, "")
                        profile_fields = {
                            "lrn": lrn,
                            "first_name": first,
                            "last_name": last,
                            "middle_initial": str(row.get("middle_initial") or "").strip(),
                            "suffix": str(row.get("suffix") or "").strip(),
                            "birthdate": birthdate,
                            "sex": sex,
                            "contact_number": str(row.get("contact_number") or "").strip(),
                            "address": str(row.get("address") or "").strip(),
                            "guardian_name": str(row.get("guardian_name") or "").strip(),
                            "guardian_email": str(row.get("guardian_email") or "").strip(),
                            "guardian_contact_number": str(row.get("guardian_contact_number") or "").strip(),
                        }
                        valid_rows.append({"row": idx, "lrn": lrn, "email": email, "profile_fields": profile_fields})
                        seen_lrns.add(lrn)
                        if email:
                            seen_emails.add(email)

                    request.session["student_import_pending"] = {
                        "academic_year_id": academic_year.pk,
                        "section_id": section.pk,
                        "valid_rows": valid_rows,
                        "rejected_rows": rejected_rows,
                    }
                    report = {
                        "valid_preview": len(valid_rows),
                        "invalid": len(rejected_rows),
                        "rejected_rows": rejected_rows,
                        "preview": True,
                    }
    context = {"form": form, "report": report}
    return render(request, "accounts/student_records_import.html", context)


@perm_required("bulk_import_student_records")
def student_import_template(request):
    import openpyxl

    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.title = "Students"
    headers = StudentRecordsImportForm.CSV_COLUMNS
    worksheet.append([header.replace("_", " ").title() for header in headers])
    worksheet.append([
        "123456789012", "Juan", "Dela Cruz", "A", "", "2010-01-15",
        "M", "juan@example.com", "09171234567", "Sample Address",
        "Maria Dela Cruz", "maria@example.com", "09181234567",
    ])
    for cell in worksheet[1]:
        cell.font = openpyxl.styles.Font(bold=True)
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions

    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="student_import_template.xlsx"'
    return response


@perm_required("bulk_import_student_records")
def student_import_rejected_download(request):
    rejected = request.session.get("student_import_rejected", [])
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Row", "Reason"])
    for item in rejected:
        writer.writerow([item.get("row", ""), item.get("reason", "")])
    response = HttpResponse(output.getvalue(), content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="rejected_student_rows.csv"'
    return response


@perm_required("bulk_import_students_to_vc")
def vc_students_import(request, vc_pk):
    vc = get_object_or_404(VirtualClassroom, pk=vc_pk)
    if vc.status != VirtualClassroom.STATUS_ACTIVE:
        return HttpResponseForbidden("Archived classrooms are read-only.")
    form = VCStudentsImportForm(request.POST or None, request.FILES or None)
    report = None
    if request.method == "POST":
        form = VCStudentsImportForm(request.POST, request.FILES)
        if form.is_valid():
            rows = parse_csv_rows(form.cleaned_data["csv_file"])
            if not rows:
                form.add_error("csv_file", "CSV is empty or could not be parsed.")
            else:
                enrolled, skipped, errors = 0, 0, []
                for idx, row in enumerate(rows, start=2):
                    student = None
                    email = (row.get("email") or "").strip().lower()
                    lrn = (row.get("lrn") or "").strip()
                    if email:
                        user = User.objects.filter(email=email).first()
                        student = getattr(user, "student_profile", None) if user else None
                    if student is None and lrn:
                        student = StudentProfile.objects.filter(lrn=lrn).first()
                    if student is None:
                        skipped += 1
                        continue
                    try:
                        enrollment, created = VirtualClassroomEnrollment.objects.get_or_create(
                            virtual_classroom=vc,
                            student=student,
                            defaults={"status": VirtualClassroomEnrollment.STATUS_ACTIVE},
                        )
                        if created:
                            enrolled += 1
                        else:
                            if enrollment.status == VirtualClassroomEnrollment.STATUS_ACTIVE:
                                skipped += 1
                            else:
                                enrollment.status = VirtualClassroomEnrollment.STATUS_ACTIVE
                                enrollment.removed_at = None
                                enrollment.save(update_fields=["status", "removed_at"])
                                enrolled += 1
                    except Exception as exc:
                        errors.append(f"Row {idx}: {exc}")
                report = {"enrolled": enrolled, "skipped": skipped, "errors": errors}
                if enrolled:
                    messages.success(request, f"Enrolled {enrolled} student(s) into {vc}.")
                elif not errors:
                    messages.warning(request, "No new students were enrolled.")
    return render(
        request,
        "accounts/vc_students_import.html",
        {"form": form, "vc": vc, "report": report},
    )

@perm_required("unlock_account")
def account_unlock(request, pk):
    """Clear a lockout without changing the password.

    Reached from the System Admin "Locked Accounts" card and from the student
    record list. POST-only, because a GET that changes account state can be
    triggered by a prefetch or a link preview.
    """
    user = get_object_or_404(User, pk=pk)

    if request.method != "POST":
        return redirect("accounts:employee_account_list")

    try:
        cleared = unlock_user_account(user, actor=request.user)
    except AccountActionError as exc:
        messages.error(request, str(exc))
        return redirect(_account_recovery_return_url(user))

    verb = "Unlocked {} ({} failed attempt(s) cleared).".format(
        user.email, cleared
    ) if cleared else "Unlocked {}.".format(user.email)
    messages.success(request, verb)
    return redirect(_account_recovery_return_url(user))


def _account_recovery_return_url(user):
    """Send the administrator back to whichever list holds this account."""
    if hasattr(user, "student_profile"):
        return "accounts:student_record_list"
    return "accounts:employee_account_list"


@perm_required("reset_account_password")
def admin_reset_password(request, pk):
    """Issue a temporary password to a user who cannot use the emailed reset.

    The forgot-password link on the login page needs a working mailbox. This is
    the fallback for when it does not: the administrator sets a password here,
    reads it out or writes it on a slip, and the user is forced to choose their
    own at next sign-in.
    """
    user = get_object_or_404(User, pk=pk)
    initial = {}
    if request.method != "POST":
        initial["new_password"] = generate_temporary_password()
    else:
        initial["new_password"] = (request.POST.get("new_password") or "").strip()

    form = AdminResetPasswordForm(request.POST or None, initial=initial)

    if request.method == "POST" and form.is_valid():
        try:
            result = issue_temporary_password(
                user,
                new_password=form.cleaned_data["new_password"],
                actor=request.user,
            )
        except AccountActionError as exc:
            form.add_error("new_password", str(exc))
        else:
            messages.success(
                request,
                "Temporary password issued for {}. The account is unlocked and "
                "{} must set their own password at next sign-in.".format(
                    user.email, user.get_full_name() or "the user"
                ),
            )
            if result["was_locked"]:
                messages.info(
                    request,
                    "{} had been locked; the lock has been cleared.".format(user.email),
                )
            for warning in result["warnings"]:
                messages.warning(request, warning)
            return redirect(_account_recovery_return_url(user))

    context = {
        "form": form,
        "target_user": user,
        "is_student": hasattr(user, "student_profile"),
        "return_url": _account_recovery_return_url(user),
    }
    return render(request, "accounts/admin_reset_password.html", context)


@perm_required("reset_account_password")
def admin_reset_password_generate(request):
    """Hand the reset form a fresh compliant password without saving anything."""
    return JsonResponse({"ok": True, "password": generate_temporary_password()})


@perm_required("accounts.role_based_access_control")
def role_assignment_list(request):
    assignments = RoleAssignment.objects.select_related(
        "user", "role"
    ).order_by("role__code", "user__email")
    context = {
        "assignments": assignments,
        "form": RoleAssignmentForm(),
        "roles": Role.objects.all(),
    }
    return render(request, "accounts/role_assignment_list.html", context)


@perm_required("accounts.role_based_access_control")
def role_assignment_add(request):
    if request.method != "POST":
        return redirect("accounts:role_assignment_list")
    form = RoleAssignmentForm(request.POST)
    if form.is_valid():
        user = form.cleaned_data["user"]
        role = form.cleaned_data["role"]
        RoleAssignment.objects.update_or_create(
            user=user,
            role=role,
            defaults={"academic_year": None},
        )
        ActivityLog.objects.create(
            user=request.user,
            action="role_assignment_added",
            related_entity_type="RoleAssignment",
            related_entity_id=user.pk,
        )
        messages.success(
            request,
            f"Assigned role '{role.get_code_display()}' to {user.email}.",
        )
    else:
        for error in form.errors.values():
            messages.error(request, " ".join(error))
    return redirect("accounts:role_assignment_list")


@perm_required("accounts.role_based_access_control")
def role_assignment_remove(request, pk):
    if request.method != "POST":
        return redirect("accounts:role_assignment_list")
    assignment = get_object_or_404(RoleAssignment, pk=pk)
    user_id = assignment.user_id
    assignment.delete()
    ActivityLog.objects.create(
        user=request.user,
        action="role_assignment_removed",
        related_entity_type="RoleAssignment",
        related_entity_id=user_id,
    )
    messages.success(request, "Role assignment removed.")
    return redirect("accounts:role_assignment_list")
