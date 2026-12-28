from django.contrib import messages
from django.db import IntegrityError
from django.db.models import Q, Sum
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.academic_structure.models import Section, Subject
from apps.accounts.decorators import perm_required
from apps.accounts.models import StudentProfile
from apps.accounts.ordering import order_students
from apps.accounts.campus import scoped_classrooms, user_can_read_grade

from apps.assessments.models import Assessment, Submission
from apps.attendance.models import AttendanceRecord, AttendanceSession
from apps.communication.models import ClassAnnouncement
from apps.teaching_learning.models import LearningResource

from .forms import AddStudentForm, VirtualClassroomEnrollForm, VirtualClassroomForm
from .models import VirtualClassroom, VirtualClassroomEnrollment

ADMIN_ROLES = (
    "registrar",
    "assistant_principal",
    "system_admin",
    "principal",
    "elementary_principal",
)


def _classrooms_for_user(user):
    if user.is_superuser:
        return VirtualClassroom.objects.all()
    if user.groups.filter(name__in=ADMIN_ROLES).exists():
        # A principal in ADMIN_ROLES is campus-bound; hand them only their own
        # grade band, not the other campus's classrooms.
        return scoped_classrooms(VirtualClassroom.objects.all(), user)
    if user.groups.filter(name="teacher").exists():
        return VirtualClassroom.objects.filter(teacher=user)
    if user.groups.filter(name="student").exists() and hasattr(user, "student_profile"):
        return VirtualClassroom.objects.filter(
            enrollments__student=user.student_profile,
            enrollments__status=VirtualClassroomEnrollment.STATUS_ACTIVE,
            status=VirtualClassroom.STATUS_ACTIVE,
        ).distinct()
    return VirtualClassroom.objects.none()


def _can_access_classroom(classroom, user):
    if user.is_superuser:
        return True
    if user.groups.filter(name__in=ADMIN_ROLES).exists():
        return user_can_read_grade(user, classroom.section.grade_level)
    if user.groups.filter(name="teacher").exists():
        return classroom.teacher_id == user.id
    if (
        user.groups.filter(name="student").exists()
        and hasattr(user, "student_profile")
        and classroom.enrollments.filter(
            student=user.student_profile,
            status=VirtualClassroomEnrollment.STATUS_ACTIVE,
        ).exists()
    ):
        return True
    return False


def _can_teach_classroom(classroom, user):
    if user.is_superuser:
        return True
    return classroom.teacher_id == user.id


def _session_stats(session):
    records = list(session.records.all())
    counts = {"present": 0, "late": 0, "absent": 0, "excused": 0, "total": len(records)}
    for r in records:
        if r.status == AttendanceRecord.PRESENT_ON_TIME:
            counts["present"] += 1
        elif r.status == AttendanceRecord.PRESENT_LATE:
            counts["late"] += 1
        elif r.status == AttendanceRecord.ABSENT_EXCUSED:
            counts["excused"] += 1
        elif r.status == AttendanceRecord.ABSENT_UNEXCUSED:
            counts["absent"] += 1
    return counts


@perm_required("view_virtual_classroom")
def classroom_list(request):
    q = request.GET.get("q", "").strip()
    subject_type = request.GET.get("subject_type", "").strip()
    grade_level = request.GET.get("grade_level", "").strip()
    classrooms = _classrooms_for_user(request.user).select_related(
        "subject", "section", "academic_year", "teacher", "teacher__employee_profile"
    )
    if q:
        classrooms = classrooms.filter(
            Q(subject__name__icontains=q)
            | Q(section__name__icontains=q)
            | Q(academic_year__label__icontains=q)
            | Q(teacher__email__icontains=q)
            | Q(teacher__employee_profile__first_name__icontains=q)
            | Q(teacher__employee_profile__last_name__icontains=q)
            | Q(grading_period__icontains=q)
        )
    if subject_type in dict(Subject.SUBJECT_TYPE_CHOICES):
        classrooms = classrooms.filter(subject__subject_type=subject_type)
    else:
        subject_type = ""
    try:
        grade_value = int(grade_level)
    except (TypeError, ValueError):
        grade_value = None
    valid_grades = {value for value, _label in Section.GRADE_LEVEL_CHOICES}
    if grade_value in valid_grades:
        classrooms = classrooms.filter(section__grade_level=grade_value)
        grade_level = str(grade_value)
    else:
        grade_level = ""
    classrooms = classrooms.order_by("section__grade_level", "subject__name", "section__name")
    return render(
        request,
        "virtual_classrooms/classroom_list.html",
        {
            "classrooms": classrooms,
            "q": q,
            "subject_type": subject_type,
            "subject_types": Subject.SUBJECT_TYPE_CHOICES,
            "grade_level": grade_level,
            "grade_levels": Section.GRADE_LEVEL_CHOICES,
        },
    )


@perm_required("create_virtual_classroom")
def classroom_add(request):
    # Any holder of `create_virtual_classroom` may create a classroom here --
    # including a teacher who was granted the permission -- rather than being
    # limited to the registrar/coordinator role groups.
    instance = None
    if request.method == "POST":
        year_id = request.POST.get("academic_year", "")
        section_id = request.POST.get("section", "")
        subject_id = request.POST.get("subject", "")
        if all(value.isdecimal() for value in (year_id, section_id, subject_id)):
            instance = VirtualClassroom.objects.filter(
                academic_year_id=year_id,
                section_id=section_id,
                subject_id=subject_id,
                status=VirtualClassroom.STATUS_ACTIVE,
            ).first()
    form = VirtualClassroomForm(
        request.POST or None, request.FILES or None, instance=instance
    )
    if request.method == "POST" and form.is_valid():
        try:
            classroom = form.save(commit=False)
            if classroom.teacher_id is None:
                from .services import pick_section_teacher

                classroom.teacher = pick_section_teacher(
                    classroom.section,
                    preferred=getattr(classroom.section, "adviser", None),
                    exclude_classroom=instance,
                )
            classroom.save()
        except IntegrityError:
            messages.error(request, "A classroom for this subject, section, year and grading period already exists.")
            return render(
                request,
                "virtual_classrooms/classroom_form.html",
                {"form": form, "title": "Add Virtual Classroom"},
            )
        from .services import populate_classroom_defaults

        populate_classroom_defaults(classroom)
        try:
            from apps.communication.notifications import notify_teacher_classroom_assignment

            notify_teacher_classroom_assignment(classroom, assigned_by=request.user)
        except Exception:
            pass
        messages.success(
            request,
            "Virtual classroom updated for the new grading period."
            if instance else "Virtual classroom created successfully.",
        )
        return redirect(reverse("classrooms:classroom_detail", args=[classroom.pk]))
    return render(
        request,
        "virtual_classrooms/classroom_form.html",
        {"form": form, "title": "Add Virtual Classroom"},
    )


@perm_required("view_virtual_classroom")
def classroom_detail(request, pk):
    classroom = get_object_or_404(VirtualClassroom, pk=pk)
    if not _can_access_classroom(classroom, request.user):
        return HttpResponseForbidden("You do not have permission to access this page.")
    enrollments = order_students(
        classroom.enrollments.select_related("student").filter(
            status=VirtualClassroomEnrollment.STATUS_ACTIVE
        ),
        prefix="student__",
    )
    is_teacher = (
        classroom.status == VirtualClassroom.STATUS_ACTIVE
        and _can_teach_classroom(classroom, request.user)
    )

    topics = (
        classroom.topics.prefetch_related("resource_placements__resource")
        .order_by("order", "id")
    )
    topic_rows = []
    for topic in topics:
        topic_rows.append(
            {
                "topic": topic,
                "placements": topic.resource_placements.select_related("resource")
                .filter(resource__status=LearningResource.STATUS_ACTIVE)
                .order_by("-resource__created_at"),
            }
        )

    assessments = (
        classroom.assessment_assignments.select_related("assessment")
        .filter(assessment__status=Assessment.STATUS_ACTIVE)
        .order_by("-assessment__submission_deadline")
    )
    assessment_rows = []
    for aa in assessments:
        a = aa.assessment
        submitted = aa.submissions.count()
        submissions = (
            aa.submissions.select_related("student")
            .order_by("-submitted_at")[:8]
        )
        assessment_rows.append(
            {
                "assignment": aa,
                "assessment": a,
                "submitted": submitted,
                "total": enrollments.count(),
                "submissions": submissions,
            }
        )

    # Per-student performance: avg % across this class's graded submissions
    assessment_max = {}
    for aa in assessments:
        total = (
            aa.assessment.parts.aggregate(total=Sum("points"))["total"]
            or 0
        )
        assessment_max[aa.assessment_id] = float(total)
    student_rows = []
    for e in enrollments:
        subs = Submission.objects.filter(
            assessment_assignment__virtual_classroom=classroom,
            student=e.student,
            total_score__isnull=False,
        )
        ssum = 0
        smax = 0
        for s in subs:
            mx = assessment_max.get(s.assessment_assignment.assessment_id, 0)
            if mx and s.total_score is not None:
                ssum += float(s.total_score)
                smax += mx
        avg_pct = round(ssum / smax * 100) if smax else 0
        att_rows = AttendanceRecord.objects.filter(
            session__virtual_classroom=classroom,
            student=e.student,
        )
        present = att_rows.filter(status__in=[AttendanceRecord.PRESENT_ON_TIME, AttendanceRecord.PRESENT_LATE]).count()
        att_total = att_rows.count()
        att_pct = round(present / att_total * 100) if att_total else 0
        student_rows.append(
            {
                "student": e.student,
                "assessments": subs.count(),
                "avg_pct": avg_pct,
                "att_pct": att_pct,
            }
        )

    sessions = (
        AttendanceSession.objects.filter(virtual_classroom=classroom)
        .prefetch_related("records")
        .order_by("-session_date")
    )
    session_rows = []
    for session in sessions:
        session_rows.append({"session": session, "stats": _session_stats(session)})

    announcements = classroom.announcements.filter(
        status=ClassAnnouncement.STATUS_ACTIVE
    ).order_by("-posted_at")
    try:
        from apps.communication.views import _filter_by_target_role

        announcements = _filter_by_target_role(announcements, request.user)
    except Exception:
        from apps.communication.models import user_matches_target_role

        announcements = [a for a in announcements if user_matches_target_role(request.user, getattr(a, "target_role", "all"))]

    try:
        group_messages = (
            classroom.group_messages.select_related("sender")
            .order_by("sent_at")[:50]
        )
    except Exception:
        group_messages = []

    # People this user may privately message within this classroom, using the
    # same directional rule the messaging API and WebSocket consumer enforce
    # (teacher <-> the class's students; staff both ways). Reusing that rule is
    # what stops the panel from offering a peer the send path would then reject.
    personal_contacts = []
    try:
        from apps.communication.access import messageable_contacts

        _contacts, _by_classroom = messageable_contacts(request.user)
        personal_contacts = _by_classroom.get(str(classroom.pk), [])
    except Exception:
        personal_contacts = []

    context = {
        "classroom": classroom,
        "is_read_only": classroom.status != VirtualClassroom.STATUS_ACTIVE,
        "now": timezone.now(),
        "is_teacher": is_teacher,
        "is_student": request.user.groups.filter(name="student").exists() and not is_teacher,
        "enrollments": enrollments,
        "students_count": enrollments.count(),
        "topics_count": classroom.topics.count(),
        "materials_count": classroom.resource_placements.count(),
        "assessments_count": assessments.count(),
        "topic_rows": topic_rows,
        "assessment_rows": assessment_rows,
        "student_rows": student_rows,
        "session_rows": session_rows,
        "announcements": announcements,
        "group_messages": group_messages,
        "personal_contacts": personal_contacts,
    }
    return render(request, "virtual_classrooms/classroom_detail.html", context)


@perm_required("update_virtual_classroom")
def classroom_update(request, pk):
    classroom = get_object_or_404(VirtualClassroom, pk=pk)
    if classroom.status != VirtualClassroom.STATUS_ACTIVE:
        return HttpResponseForbidden("Archived classrooms are read-only.")
    old_teacher_id = classroom.teacher_id
    form = VirtualClassroomForm(request.POST or None, request.FILES or None, instance=classroom)
    form.fields.pop("status", None)
    if request.method == "POST" and form.is_valid():
        try:
            updated_classroom = form.save()
        except IntegrityError:
            messages.error(request, "A classroom for this subject, section, year and grading period already exists.")
            return render(
                request,
                "virtual_classrooms/classroom_form.html",
                {"form": form, "classroom": classroom, "title": "Update Virtual Classroom"},
            )
        if updated_classroom.teacher_id and updated_classroom.teacher_id != old_teacher_id:
            try:
                from apps.communication.notifications import notify_teacher_classroom_assignment

                notify_teacher_classroom_assignment(updated_classroom, assigned_by=request.user)
            except Exception:
                pass
        messages.success(request, "Virtual classroom updated successfully.")
        return redirect(reverse("classrooms:classroom_detail", args=[classroom.pk]))
    return render(
        request,
        "virtual_classrooms/classroom_form.html",
        {"form": form, "classroom": classroom, "title": "Update Virtual Classroom"},
    )


@perm_required("archive_virtual_classroom")
def classroom_archive(request, pk):
    if request.method == "POST":
        classroom = get_object_or_404(VirtualClassroom, pk=pk)
        if classroom.status != VirtualClassroom.STATUS_ARCHIVED:
            classroom.status = VirtualClassroom.STATUS_ARCHIVED
            classroom.save(update_fields=["status"])
        messages.success(request, "Virtual classroom archived.")
        if "application/json" in request.headers.get("Accept", ""):
            return JsonResponse({"ok": True, "status": classroom.status})
    elif "application/json" in request.headers.get("Accept", ""):
        return JsonResponse({"ok": False, "message": "A POST request is required."}, status=405)
    return redirect(reverse("classrooms:classroom_list"))


@perm_required("enroll_students_to_vc")
def classroom_enroll(request, pk):
    classroom = get_object_or_404(VirtualClassroom, pk=pk)
    if classroom.status != VirtualClassroom.STATUS_ACTIVE:
        return HttpResponseForbidden("Archived classrooms are read-only.")
    form = VirtualClassroomEnrollForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        selected = form.cleaned_data["students"]
        created = 0
        for student in selected:
            try:
                VirtualClassroomEnrollment.objects.create(
                    virtual_classroom=classroom,
                    student=student,
                )
                created += 1
            except IntegrityError:
                continue
        if created:
            messages.success(request, f"Enrolled {created} student(s).")
        else:
            messages.info(request, "No new students were enrolled (some may already be enrolled).")
        return redirect(reverse("classrooms:classroom_detail", args=[classroom.pk]))
    active_ids = classroom.enrollments.filter(
        status=VirtualClassroomEnrollment.STATUS_ACTIVE
    ).values_list("student_id", flat=True)
    form.fields["students"].queryset = form.fields["students"].queryset.exclude(
        id__in=active_ids
    )
    return render(
        request,
        "virtual_classrooms/enroll.html",
        {"form": form, "classroom": classroom},
    )


@perm_required("add_student_to_class")
def classroom_add_student(request, pk):
    classroom = get_object_or_404(VirtualClassroom, pk=pk)
    if classroom.status != VirtualClassroom.STATUS_ACTIVE:
        return HttpResponseForbidden("Archived classrooms are read-only.")
    active_ids = classroom.enrollments.filter(
        status=VirtualClassroomEnrollment.STATUS_ACTIVE
    ).values_list("student_id", flat=True)
    form = AddStudentForm(request.POST or None)
    form.fields["student"].queryset = order_students(
        StudentProfile.objects.exclude(id__in=active_ids)
    )
    if request.method == "POST" and form.is_valid():
        try:
            VirtualClassroomEnrollment.objects.create(
                virtual_classroom=classroom,
                student=form.cleaned_data["student"],
            )
            messages.success(request, "Student added to the classroom.")
        except IntegrityError:
            messages.error(request, "This student is already enrolled in the classroom.")
        return redirect(reverse("classrooms:classroom_detail", args=[classroom.pk]))
    return render(
        request,
        "virtual_classrooms/add_student.html",
        {"form": form, "classroom": classroom},
    )


@perm_required("archive_student_from_class")
def classroom_remove_student(request, pk, enrollment_pk):
    classroom = get_object_or_404(VirtualClassroom, pk=pk)
    if classroom.status != VirtualClassroom.STATUS_ACTIVE:
        return HttpResponseForbidden("Archived classrooms are read-only.")
    if request.method == "POST":
        enrollment = get_object_or_404(
            VirtualClassroomEnrollment,
            pk=enrollment_pk,
            virtual_classroom=classroom,
        )
        enrollment.status = VirtualClassroomEnrollment.STATUS_REMOVED
        from django.utils import timezone

        enrollment.removed_at = timezone.now()
        enrollment.save()
        messages.success(request, "Student removed from the classroom.")
    return redirect(reverse("classrooms:classroom_detail", args=[pk]))
