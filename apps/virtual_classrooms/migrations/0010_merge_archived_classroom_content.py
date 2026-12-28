from django.db import IntegrityError, migrations, models, transaction


def has_unique_collision(model, instance, relation, canonical_id, using):
    """Keep a child on its archived room if merging would violate a unique key."""
    if relation.one_to_one or relation.unique:
        if model.objects.using(using).filter(**{relation.attname: canonical_id}).exclude(pk=instance.pk).exists():
            return True
    constraints = list(model._meta.constraints)
    constraints.extend(
        models.UniqueConstraint(fields=fields, name="legacy_unique_together")
        for fields in model._meta.unique_together
    )
    for constraint in constraints:
        if not isinstance(constraint, models.UniqueConstraint):
            continue
        if constraint.condition is not None or not constraint.fields or relation.name not in constraint.fields:
            continue
        lookup = {}
        for field_name in constraint.fields:
            field = model._meta.get_field(field_name)
            lookup[field.attname] = canonical_id if field_name == relation.name else getattr(instance, field.attname)
        if model.objects.using(using).filter(**lookup).exclude(pk=instance.pk).exists():
            return True
    return False


def merge_classroom_content(apps, schema_editor):
    VirtualClassroom = apps.get_model("virtual_classrooms", "VirtualClassroom")
    Enrollment = apps.get_model("virtual_classrooms", "VirtualClassroomEnrollment")
    using = schema_editor.connection.alias
    active = {
        (room.subject_id, room.section_id, room.academic_year_id): room.pk
        for room in VirtualClassroom.objects.using(using).filter(status="active")
    }

    for archived in VirtualClassroom.objects.using(using).filter(status="archived").iterator():
        key = (archived.subject_id, archived.section_id, archived.academic_year_id)
        canonical_id = active.get(key)
        if canonical_id is None:
            continue
        for model in apps.get_models():
            if model is Enrollment:
                # The canonical classroom already has the live roster. Removed
                # enrollment history is retained against its original room.
                continue
            for relation in model._meta.fields:
                if not isinstance(relation, (models.ForeignKey, models.OneToOneField)):
                    continue
                if relation.remote_field.model is not VirtualClassroom:
                    continue
                rows = model.objects.using(using).filter(**{relation.attname: archived.pk})
                for instance in rows.iterator():
                    if has_unique_collision(model, instance, relation, canonical_id, using):
                        continue
                    try:
                        with transaction.atomic(using=using):
                            setattr(instance, relation.attname, canonical_id)
                            instance.save(using=using, update_fields=[relation.name])
                    except IntegrityError:
                        # Keep the original record attached to its archived
                        # room when an uncommon database constraint conflicts.
                        continue


class Migration(migrations.Migration):
    dependencies = [
        ("virtual_classrooms", "0009_retire_archived_duplicate_enrollments"),
        ("assessments", "0013_assessment_auto_release"),
        ("attendance", "0002_alter_attendancerecord_options_and_more"),
        ("communication", "0011_alter_notification_notification_type"),
        ("teaching_learning", "0003_learningresource_share_to_repository"),
    ]

    operations = [
        migrations.RunPython(merge_classroom_content, migrations.RunPython.noop),
    ]
