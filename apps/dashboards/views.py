from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.http import HttpResponseForbidden, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from apps.accounts.decorators import has_role
from apps.accounts.context_processors import ROLE_DASHBOARD_URLS, get_user_role
from . import context as dashboards_context


@ensure_csrf_cookie
@never_cache
@login_required
def hub(request):
    return render(request, "frontend/index.html")


def _require_role(user, role_code):
    # Student accounts are identified by their one-to-one profile throughout
    # the enrollment and notification flows. Keep dashboard access consistent
    # with those flows if a student's role group was not synchronized.
    if role_code == "student" and getattr(user, "student_profile", None) is not None:
        return True
    return has_role(user, role_code)


def _deny_dashboard_access(request):
    """Send signed-in users to their own dashboard when a stale/wrong-role URL is opened."""
    role = get_user_role(request.user)
    if not role and getattr(request.user, "student_profile", None) is not None:
        role = "student"
    dashboard_name = ROLE_DASHBOARD_URLS.get(role)
    if dashboard_name:
        target = reverse(dashboard_name)
        if request.path != target:
            return redirect(target)
    return HttpResponseForbidden("You do not have access to this dashboard.")


@ensure_csrf_cookie
@never_cache
@login_required
def system_admin(request, route=None):
    if not _require_role(request.user, "system_admin"):
        return _deny_dashboard_access(request)
    ctx = dashboards_context.system_admin_context(request.user)
    return render(request, "frontend/system_admin.html", ctx)


@ensure_csrf_cookie
@never_cache
@login_required
def registrar(request, route=None):
    if not (
        _require_role(request.user, "registrar")
        or _require_role(request.user, "system_admin")
    ):
        return _deny_dashboard_access(request)
    ctx = dashboards_context.registrar_context(request.user)
    return render(request, "frontend/registrar.html", ctx)


@ensure_csrf_cookie
@never_cache
@login_required
def teacher(request, route=None):
    if not _require_role(request.user, "teacher"):
        return _deny_dashboard_access(request)
    ctx = dashboards_context.teacher_context(request.user)
    return render(request, "frontend/teacher.html", ctx)


@ensure_csrf_cookie
@never_cache
@login_required
def principal(request, route=None):
    """The Principal dashboard, shared by both campuses.

    The whole-school Principal (``principal``) and legacy Elementary Principal
    (``elementary_principal``) reach this same view and the same template. The
    campus is not a different screen, it is a different set of rows: which
    grade bands, sections, classrooms and announcements get loaded is decided
    per-request in ``principal_context`` from the caller's campus scope.

    ``?year=<id>`` is the Academic Year filter. It re-scopes the payload server
    side, so the numbers behind the filter are the numbers of the year the
    filter names -- not the active year relabelled.
    """
    if not (
        _require_role(request.user, "principal")
        or _require_role(request.user, "elementary_principal")
    ):
        return _deny_dashboard_access(request)
    ctx = dashboards_context.principal_context(
        request.user, academic_year=request.GET.get("year")
    )
    return render(request, "frontend/principal.html", ctx)


@ensure_csrf_cookie
@never_cache
@login_required
def academic_coordinator(request, route=None):
    if not _require_role(request.user, "assistant_principal"):
        return _deny_dashboard_access(request)
    ctx = dashboards_context.assistant_principal_context(request.user)
    return render(request, "frontend/academic_coordinator.html", ctx)


@never_cache
@login_required
def live_dashboard_data(request):
    """Return the signed-in role dashboard data for in-place refreshes."""
    user = request.user
    if _require_role(user, "system_admin"):
        ctx = dashboards_context.system_admin_context(user)
    elif _require_role(user, "registrar"):
        ctx = dashboards_context.registrar_context(user)
    elif _require_role(user, "teacher"):
        ctx = dashboards_context.teacher_context(user)
    elif (
        _require_role(user, "principal")
        or _require_role(user, "elementary_principal")
        or _require_role(user, "quality_audit")
    ):
        ctx = dashboards_context.principal_context(
            user, academic_year=request.GET.get("year")
        )
    elif _require_role(user, "assistant_principal"):
        ctx = dashboards_context.assistant_principal_context(user)
    elif _require_role(user, "student"):
        ctx = dashboards_context.student_context(user)
    else:
        return HttpResponseForbidden("You do not have access to this dashboard.")
    return JsonResponse(ctx.get("dashboard_json", ctx.get("qa_data", {})))


@never_cache
@login_required
def academic_coordinator_data(request):
    """Live payload for the Academic Coordinator dashboard's auto-refresh.

    Returns exactly the same ``dashboard_json`` the page is seeded with, so the
    front end can re-apply it in place and reflect new enrollments, grades,
    attendance and announcements without a manual page refresh.
    """
    if not _require_role(request.user, "assistant_principal"):
        return HttpResponseForbidden("You do not have access to this dashboard.")
    ctx = dashboards_context.assistant_principal_context(request.user)
    return JsonResponse(ctx["dashboard_json"])


@ensure_csrf_cookie
@never_cache
@login_required
def student(request, route=None):
    if not _require_role(request.user, "student"):
        return _deny_dashboard_access(request)
    ctx = dashboards_context.student_context(request.user)
    return render(request, "frontend/student.html", ctx)


@ensure_csrf_cookie
@never_cache
@login_required
def tass_administrator(request, route=None):
    """Permanent redirect to the Quality Assurance dashboard.

    The TASS Administrator (SVI Administrator) role was a duplicate of Quality
    Assurance, so the route is kept only so existing bookmarks and deep links
    keep working instead of 404ing.
    """
    target = reverse("dashboards:quality_audit")
    if route:
        target = reverse("dashboards:quality_audit_route", kwargs={"route": route})
    return redirect(target)


@ensure_csrf_cookie
@never_cache
@login_required
def quality_audit(request, route=None):
    if not _require_role(request.user, "quality_audit"):
        return _deny_dashboard_access(request)
    ctx = dashboards_context.principal_context(
        request.user, academic_year=request.GET.get("year")
    )
    return render(request, "frontend/principal.html", ctx)
