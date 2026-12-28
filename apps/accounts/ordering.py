"""Shared student ordering rule for the whole LMS."""

from django.db.models import F


def order_students(queryset, *, prefix="", leading_order=()):
    """Order every student list alphabetically by surname, then first name."""
    last_field = "{}last_name".format(prefix)
    first_field = "{}first_name".format(prefix)

    return queryset.order_by(
        *leading_order,
        F(last_field).asc(nulls_last=True),
        F(first_field).asc(nulls_last=True),
        "pk",
    )


def order_teachers(queryset, *, profile_prefix="employee_profile__"):
    """Order staff rows by employee surname, then first name and account name."""
    last_name = "{}last_name".format(profile_prefix)
    first_name = "{}first_name".format(profile_prefix)
    return queryset.order_by(
        F(last_name).asc(nulls_last=True),
        F(first_name).asc(nulls_last=True),
        "email",
        "pk",
    )
