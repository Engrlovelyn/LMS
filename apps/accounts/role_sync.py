from django.contrib.auth.models import Group

from .models import Role, RoleAssignment


def sync_user_role_groups(user):
    """Repair stale Django group membership from the persistent role records."""
    if not getattr(user, "is_authenticated", False) or user.is_superuser:
        return
    assigned_role_codes = set(
        RoleAssignment.objects.filter(user=user).values_list("role__code", flat=True)
    )
    # Legacy/system accounts may be assigned only through Django's Group
    # table.  Keep recognizing and repairing those groups too; otherwise a
    # valid system_admin account can get a dashboard with an empty permission
    # set and the sidebar script hides almost every item.
    assigned_role_codes.update(
        user.groups.filter(name__in=Role.Code.values).values_list("name", flat=True)
    )
    role_codes = assigned_role_codes

    from .rbac import permission_for, permissions_for_role

    for code in role_codes:
        group, _created = Group.objects.get_or_create(name=code)
        # Preserve deliberately customized non-empty groups.  Seed only an
        # existing or newly-created empty role group, which covers fresh setup
        # and stale/migrated accounts without undoing role-manager edits.
        if group.permissions.count() == 0:
            permissions = [
                permission
                for permission in (
                    permission_for(codename)
                    for codename in permissions_for_role(code)
                )
                if permission is not None
            ]
            group.permissions.add(*permissions)
    group_codes = set(
        user.groups.filter(name__in=Role.Code.values).values_list("name", flat=True)
    )
    missing_codes = role_codes - group_codes
    if missing_codes:
        groups = list(Group.objects.filter(name__in=missing_codes))
        user.groups.add(*groups)
        for cache_name in (
            "_perm_cache",
            "_user_perm_cache",
            "_group_perm_cache",
        ):
            if hasattr(user, cache_name):
                delattr(user, cache_name)


class RoleGroupSyncMiddleware:
    """Keep legacy Django permission checks aligned with persistent roles."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        sync_user_role_groups(getattr(request, "user", None))
        return self.get_response(request)
