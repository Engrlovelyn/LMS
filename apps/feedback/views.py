import mimetypes
import os

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.http import FileResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .forms import FeedbackReportForm, FeedbackStatusForm
from .models import FeedbackReport


def _is_system_admin(user):
    return user.is_superuser or user.groups.filter(name="system_admin").exists()


def _admin_dashboard(request, **extra_context):
    """Render feedback pages inside the current System Administrator UI."""
    from apps.dashboards.context import system_admin_context

    context = system_admin_context(request.user)
    context.update(extra_context)
    context["feedback_page"] = True
    return render(request, "frontend/system_admin.html", context)


@login_required
@require_POST
def feedback_submit(request):
    form = FeedbackReportForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse(
            {"ok": False, "errors": form.errors.get_json_data()},
            status=400,
        )

    report = form.save(commit=False)
    report.submitted_by = request.user
    with transaction.atomic():
        report.save()
        from apps.accounts.models import User
        from apps.communication.models import Notification

        admins = User.objects.filter(is_active=True).filter(
            Q(is_superuser=True) | Q(groups__name="system_admin")
        ).distinct()
        submitter = request.user.get_full_name() or request.user.email
        category = report.get_category_display().lower()
        for admin in admins:
            Notification.objects.get_or_create(
                recipient=admin,
                notification_type=Notification.TYPE_MESSAGE,
                source_type="feedback_new",
                source_id=report.pk,
                defaults={
                    "title": "New user feedback",
                    "message": "{} submitted {} feedback.".format(submitter, category),
                    "url": reverse("feedback:detail", args=[report.pk]),
                },
            )
    return JsonResponse(
        {"ok": True, "message": "Thank you. Your feedback was sent to the System Administrator."}
    )


@login_required
@require_GET
def feedback_inbox(request):
    if not _is_system_admin(request.user):
        return HttpResponseForbidden("Only the System Administrator may view feedback reports.")

    reports = FeedbackReport.objects.select_related("submitted_by")
    page = Paginator(reports, 25).get_page(request.GET.get("page"))
    return _admin_dashboard(request, feedback_list_page=page)


@login_required
@require_GET
def feedback_my_reports(request):
    reports = FeedbackReport.objects.filter(submitted_by=request.user)
    page = Paginator(reports, 25).get_page(request.GET.get("page"))
    return render(request, "feedback/my_reports.html", {"page": page})


@login_required
@require_GET
def feedback_detail(request, pk):
    if not _is_system_admin(request.user):
        return HttpResponseForbidden("Only the System Administrator may view feedback reports.")

    report = get_object_or_404(
        FeedbackReport.objects.select_related("submitted_by"),
        pk=pk,
    )
    return _admin_dashboard(
        request,
        feedback_report=report,
        status_form=FeedbackStatusForm(initial={"status": report.status}),
    )


@login_required
@require_POST
def feedback_update_status(request, pk):
    if not _is_system_admin(request.user):
        return HttpResponseForbidden("Only the System Administrator may update feedback reports.")

    report = get_object_or_404(FeedbackReport, pk=pk)
    form = FeedbackStatusForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("Choose a valid feedback status.")

    new_status = form.cleaned_data["status"]
    old_status = report.status
    report.status = new_status
    with transaction.atomic():
        report.save(update_fields=["status"])
        if report.submitted_by_id and old_status != new_status:
            from apps.communication.models import Notification

            Notification.objects.update_or_create(
                recipient_id=report.submitted_by_id,
                notification_type=Notification.TYPE_MESSAGE,
                source_type="feedback_status",
                source_id=report.pk,
                defaults={
                    "title": "Feedback status updated",
                    "message": "Your feedback report #{} is now {}.".format(
                        report.pk, report.get_status_display()
                    ),
                    "url": reverse("feedback:my_reports") + "#feedback-{}".format(report.pk),
                    "is_read": False,
                    "read_at": None,
                    "created_at": timezone.now(),
                },
            )
    return redirect("feedback:detail", pk=report.pk)


def _feedback_image_response(request, pk, *, as_attachment):
    if not _is_system_admin(request.user):
        return HttpResponseForbidden("Only the System Administrator may view feedback images.")

    report = get_object_or_404(FeedbackReport, pk=pk)
    if not report.screenshot:
        from django.http import Http404

        raise Http404("This feedback report has no image.")

    content_type = mimetypes.guess_type(report.screenshot.name)[0] or "application/octet-stream"
    if not content_type.startswith("image/"):
        content_type = "application/octet-stream"
    response = FileResponse(
        report.screenshot.open("rb"),
        as_attachment=as_attachment,
        filename=os.path.basename(report.screenshot.name),
        content_type=content_type,
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_GET
def feedback_image(request, pk):
    return _feedback_image_response(request, pk, as_attachment=False)


@login_required
@require_GET
def feedback_download(request, pk):
    return _feedback_image_response(request, pk, as_attachment=True)
