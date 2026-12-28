from django.conf import settings
from django.db import models


class FeedbackReport(models.Model):
    class Category(models.TextChoices):
        RECOMMENDATION = "recommendation", "Recommendation"
        REQUEST = "request", "Request"
        ISSUE = "issue", "Issue"

    class Status(models.TextChoices):
        PENDING = "pending", "Not yet"
        ONGOING = "ongoing", "Ongoing"
        DONE = "done", "Done"

    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="feedback_reports",
    )
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        blank=True,
        default="",
    )
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )
    description = models.TextField()
    screenshot = models.ImageField(
        upload_to="feedback/%Y/%m/",
        blank=True,
        null=True,
    )
    page_url = models.URLField(max_length=2048, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-submitted_at", "-pk"]

    def __str__(self):
        return "Feedback #{}".format(self.pk)
