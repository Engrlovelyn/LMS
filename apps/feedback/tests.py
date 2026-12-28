from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.urls import reverse
from PIL import Image

from .models import FeedbackReport

User = get_user_model()


def png_upload(name="screen.png"):
    image = Image.new("RGB", (2, 2), color="red")
    output = BytesIO()
    image.save(output, format="PNG")
    return SimpleUploadedFile(name, output.getvalue(), content_type="image/png")


class FeedbackReportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="staff-feedback@test.ph",
            password="pass12345x",
            status=User.Status.ACTIVE,
        )
        self.admin = User.objects.create_user(
            email="system-admin-feedback@test.ph",
            password="pass12345x",
            status=User.Status.ACTIVE,
        )
        self.admin.groups.add(Group.objects.get_or_create(name="system_admin")[0])

    def tearDown(self):
        for report in FeedbackReport.objects.exclude(screenshot=""):
            if report.screenshot:
                report.screenshot.storage.delete(report.screenshot.name)

    def test_user_can_submit_description_and_image(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("feedback:submit"),
            {
                "category": FeedbackReport.Category.ISSUE,
                "description": "The save button gives an error.",
                "page_url": "https://lms.example.test/classes/",
                "screenshot": png_upload(),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        report = FeedbackReport.objects.get()
        self.assertEqual(report.submitted_by, self.user)
        self.assertEqual(report.category, FeedbackReport.Category.ISSUE)
        self.assertEqual(report.description, "The save button gives an error.")
        self.assertTrue(report.screenshot)

    def test_submission_requires_a_valid_category(self):
        self.client.force_login(self.user)
        for category in ("", "other"):
            with self.subTest(category=category):
                response = self.client.post(
                    reverse("feedback:submit"),
                    {"category": category, "description": "Please review this."},
                )
                self.assertEqual(response.status_code, 400)
        self.assertFalse(FeedbackReport.objects.exists())

    def test_feedback_widget_is_rendered_on_every_standalone_dashboard(self):
        request = RequestFactory().get("/")
        request.user = self.user
        dashboards = (
            "frontend/index.html",
            "frontend/academic_coordinator.html",
            "frontend/principal.html",
            "frontend/quality_audit.html",
            "frontend/registrar.html",
            "frontend/student.html",
            "frontend/system_admin.html",
            "frontend/teacher.html",
        )

        for template_name in dashboards:
            with self.subTest(dashboard=template_name):
                rendered = render_to_string(template_name, request=request)
                self.assertIn('id="feedbackOpen"', rendered)
                self.assertIn('data-user-id="{}"'.format(self.user.pk), rendered)
                self.assertIn("How is your experience?", rendered)
                self.assertIn('name="category"', rendered)
                self.assertIn('value="recommendation">Recommendation', rendered)
                self.assertIn('value="request">Request', rendered)
                self.assertIn('value="issue">Issue', rendered)
                self.assertIn("feedback.css", rendered)

    def test_only_system_admin_can_review_and_download_feedback_images(self):
        report = FeedbackReport.objects.create(
            submitted_by=self.user,
            category=FeedbackReport.Category.ISSUE,
            description="The page layout is broken.",
            page_url="https://lms.example.test/home/",
            screenshot=png_upload(),
        )
        detail_url = reverse("feedback:detail", args=[report.pk])
        update_status_url = reverse("feedback:update_status", args=[report.pk])
        preview_url = reverse("feedback:image", args=[report.pk])
        download_url = reverse("feedback:download", args=[report.pk])

        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("feedback:admin_list")).status_code, 403)
        self.assertEqual(self.client.get(detail_url).status_code, 403)
        self.assertEqual(self.client.post(update_status_url, {"status": "done"}).status_code, 403)
        self.assertEqual(self.client.get(preview_url).status_code, 403)

        self.client.force_login(self.admin)
        inbox = self.client.get(reverse("feedback:admin_list"))
        detail = self.client.get(detail_url)
        preview = self.client.get(preview_url)
        download = self.client.get(download_url)

        self.assertEqual(inbox.status_code, 200)
        self.assertContains(inbox, "Date")
        self.assertContains(inbox, "User")
        self.assertContains(inbox, "Type")
        self.assertContains(inbox, "Status")
        self.assertContains(inbox, "Issue")
        self.assertContains(inbox, "Not yet")
        self.assertContains(inbox, reverse("feedback:detail", args=[report.pk]))
        self.assertNotContains(inbox, "The page layout is broken.")
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "The page layout is broken.")
        self.assertContains(detail, "https://lms.example.test/home/")
        self.assertContains(detail, "Download image")
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview["Content-Type"], "image/png")
        self.assertIn("inline", preview["Content-Disposition"])
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download["Content-Disposition"])

        invalid_update = self.client.post(update_status_url, {"status": "invalid"})
        self.assertEqual(invalid_update.status_code, 400)
        self.assertEqual(report.status, FeedbackReport.Status.PENDING)
        update = self.client.post(update_status_url, {"status": FeedbackReport.Status.DONE})
        self.assertRedirects(update, detail_url)
        report.refresh_from_db()
        self.assertEqual(report.status, FeedbackReport.Status.DONE)
        self.assertContains(self.client.get(detail_url), "Done")

        self.assertContains(inbox, 'id="feedbackOpen"')
        self.assertContains(inbox, "How is your experience?")
