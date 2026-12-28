from django.db import migrations
from django.utils import timezone


def retire_duplicate_enrollments(apps, schema_editor):
    VirtualClassroom = apps.get_model("virtual_classrooms", "VirtualClassroom")
    Enrollment = apps.get_model("virtual_classrooms", "VirtualClassroomEnrollment")
    alias = schema_editor.connection.alias
    active_keys = set(
        VirtualClassroom.objects.using(alias)
        .filter(status="active")
        .values_list("subject_id", "section_id", "academic_year_id")
    )
    stale = []
    rows = Enrollment.objects.using(alias).filter(
        status="active", virtual_classroom__status="archived"
    ).select_related("virtual_classroom")
    now = timezone.now()
    for enrollment in rows.iterator():
        room = enrollment.virtual_classroom
        key = (room.subject_id, room.section_id, room.academic_year_id)
        if key in active_keys:
            enrollment.status = "removed"
            enrollment.removed_at = now
            stale.append(enrollment)
    if stale:
        Enrollment.objects.using(alias).bulk_update(stale, ["status", "removed_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("virtual_classrooms", "0008_virtualclassroom_unique_active_vc_per_subject_section_year"),
    ]

    operations = [
        migrations.RunPython(retire_duplicate_enrollments, migrations.RunPython.noop),
    ]
