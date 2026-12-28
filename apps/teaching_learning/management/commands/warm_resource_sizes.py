"""Populate the file-size cache for every stored learning resource.

Object storage (Cloudflare R2) reports ``FileField.size`` with a network
request. Dashboards ask for that size for every material they render, so a
cold cache makes the first visit to each dashboard noticeably slower.

Running this after deploying (or before a demo) resolves every size once and
stores it in the shared file cache, so page loads stay fast even if the dev
server is restarted afterwards.
"""

import time

from django.core.management.base import BaseCommand

from apps.teaching_learning.models import LearningResource
from apps.teaching_learning.utils import resource_size_bytes


class Command(BaseCommand):
    help = "Fetch and cache the size of every stored learning-resource file."

    def handle(self, *args, **options):
        resources = LearningResource.objects.exclude(file="").only("id", "file")
        total = resources.count()
        self.stdout.write("Warming sizes for {} learning resource(s)...".format(total))

        started = time.perf_counter()
        resolved = 0
        failed = 0
        for resource in resources.iterator(chunk_size=100):
            size = resource_size_bytes(resource)
            if size is None:
                failed += 1
            else:
                resolved += 1

        elapsed = time.perf_counter() - started
        self.stdout.write(
            self.style.SUCCESS(
                "Cached {} size(s), {} unavailable, in {:.1f}s.".format(
                    resolved, failed, elapsed
                )
            )
        )
