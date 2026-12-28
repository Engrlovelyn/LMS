"""Assessment integrity: the proctoring-event endpoint.

These prove the security signal is recorded only for a student who is actually
enrolled and assigned the assessment, that a burst of duplicate events collapses
into one row, and that non-students / non-enrolled users are refused.
"""

import datetime
import base64
import json
from decimal import Decimal

from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import StudentProfile, User
from apps.communication.models import Notification
from apps.academic_structure.models import (
    AcademicStructureVersion,
    AcademicYear,
    Section,
    Subject,
)
from apps.assessments.models import (
    Assessment,
    AssessmentAssignment,
    AssessmentAttempt,
    AssessmentPart,
    AssessmentProctoringEvent,
    GradingComponent,
    GradingFormula,
    StudentGrade,
    Submission,
    SubmissionResponse,
)
from apps.virtual_classrooms.models import VirtualClassroom, VirtualClassroomEnrollment


def _student_user(tag, year, n):
    user = User.objects.create_user(email=f"{tag}@tass.local", password="pw")
    profile = StudentProfile.objects.create(
        user=user,
        lrn=f"LRN-{year.label}-{n:04d}",
        first_name=tag.title(),
        last_name="Student",
        birthdate=datetime.date(2009, 1, 1),
        sex="M",
    )
    return user, profile


class ProctoringEventTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.year = AcademicYear.objects.create(
            label="2026 PA",
            start_date=datetime.date(2026, 1, 1),
            end_date=datetime.date(2026, 12, 31),
            status="ACTIVE",
        )
        cls.section = Section.objects.create(
            academic_year=cls.year, name="PA - A", grade_level=9
        )
        cls.subject = Subject.objects.create(
            academic_year=cls.year, name="English", grade_level=9
        )
        cls.teacher = User.objects.create_user(email="pa_teacher@tass.local", password="pw")
        cls.teacher.groups.add(Group.objects.get_or_create(name="teacher")[0])
        cls.vc = VirtualClassroom.objects.create(
            academic_year=cls.year,
            section=cls.section,
            subject=cls.subject,
            teacher=cls.teacher,
        )
        cls.student, cls.profile = _student_user("pa_alice", cls.year, 21)
        cls.outsider, cls.profile_out = _student_user("pa_cara", cls.year, 22)
        for u in (cls.student, cls.outsider, cls.teacher):
            u.status = "active"
            u.save(update_fields=["status", "is_active"])
        VirtualClassroomEnrollment.objects.create(
            virtual_classroom=cls.vc, student=cls.profile
        )
        cls.assessment = Assessment.objects.create(
            subject=cls.subject,
            academic_year=cls.year,
            created_by=cls.teacher,
            title="Midterm",
            assessment_method=Assessment.METHOD_EXAMINATION,
            assessment_type=Assessment.TYPE_SUMMATIVE_TEST,
            status=Assessment.STATUS_ACTIVE,
            submission_deadline=timezone.now() + datetime.timedelta(days=3),
        )
        AssessmentAssignment.objects.create(
            assessment=cls.assessment, virtual_classroom=cls.vc, assigned_by=cls.teacher
        )

    def _post(self, event_type):
        return self.client.post(
            reverse("assessments:record_proctoring_event", args=[self.assessment.pk]),
            data=json.dumps({"event_type": event_type}),
            content_type="application/json",
        )

    def test_enrolled_student_can_record_event(self):
        self.client.login(username=self.student.email, password="pw")
        resp = self._post("focus_lost")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["recorded"])
        self.assertEqual(
            AssessmentProctoringEvent.objects.filter(assessment=self.assessment).count(), 1
        )

    def test_screenshot_event_reaches_teacher_activity_log_and_bell(self):
        self.client.login(username=self.student.email, password="pw")
        response = self._post("screenshot_key")
        self.assertEqual(response.status_code, 200, response.content.decode())
        event = AssessmentProctoringEvent.objects.get(
            assessment=self.assessment,
            student=self.profile,
            event_type="screenshot_key",
        )
        notification = Notification.objects.get(
            recipient=self.teacher,
            notification_type=Notification.TYPE_ASSESSMENT,
            source_type="assessment_proctoring_event",
            source_id=event.pk,
        )

        from apps.communication.notifications import can_access, notification_target
        from apps.dashboards.context import teacher_context

        self.assertTrue(can_access(notification, self.teacher))
        target = notification_target(notification, user=self.teacher)
        self.assertIn("notification_tab=activitylog", target)
        self.assertIn("notification_record_type=proctoring", target)
        self.assertIn("notification_record={}".format(event.pk), target)

        activity = teacher_context(self.teacher)["dashboard_json"]["activity"]
        logged = next(row for row in activity if row.get("recordId") == event.pk)
        self.assertEqual(logged["recordType"], "proctoring")
        self.assertIn(self.profile.last_name, logged["text"])

        self.client.force_login(self.teacher)
        opened = self.client.get(
            reverse("communication:notification_open", args=[notification.pk])
        )
        self.assertEqual(opened.status_code, 302)
        self.assertIn("notification_tab=activitylog", opened["Location"])
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)

    def test_duplicate_events_within_cooldown_collapse(self):
        self.client.login(username=self.student.email, password="pw")
        self._post("visibility_hidden")
        self._post("visibility_hidden")
        self.assertEqual(
            AssessmentProctoringEvent.objects.filter(
                assessment=self.assessment, event_type="visibility_hidden"
            ).count(),
            1,
        )

    def test_screenshot_focus_loss_is_reported_only_as_screenshot(self):
        self.client.login(username=self.student.email, password="pw")
        self._post("screenshot_key")
        response = self._post("focus_lost")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["recorded"])
        self.assertEqual(
            list(AssessmentProctoringEvent.objects.filter(
                assessment=self.assessment, student=self.profile
            ).values_list("event_type", flat=True)),
            ["screenshot_key"],
        )

    def test_blur_and_hidden_visibility_collapse_to_one_window_alert(self):
        self.client.login(username=self.student.email, password="pw")
        self._post("focus_lost")
        response = self._post("visibility_hidden")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["recorded"])
        self.assertEqual(
            AssessmentProctoringEvent.objects.filter(
                assessment=self.assessment,
                student=self.profile,
                event_type__in=["focus_lost", "visibility_hidden"],
            ).count(),
            1,
        )

    def test_tab_switch_event_notifies_the_classroom_teacher(self):
        self.client.login(username=self.student.email, password="pw")
        response = self._post("visibility_hidden")
        self.assertEqual(response.status_code, 200, response.content.decode())
        event = AssessmentProctoringEvent.objects.get(
            assessment=self.assessment,
            student=self.profile,
            event_type="visibility_hidden",
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.teacher,
                source_type="assessment_proctoring_event",
                source_id=event.pk,
            ).exists()
        )

    def test_non_enrolled_student_is_refused(self):
        self.client.login(username=self.outsider.email, password="pw")
        resp = self._post("focus_lost")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(AssessmentProctoringEvent.objects.count(), 0)

    def test_teacher_cannot_record(self):
        self.client.login(username=self.teacher.email, password="pw")
        resp = self._post("focus_lost")
        self.assertEqual(resp.status_code, 403)

    def test_unknown_event_type_is_rejected(self):
        self.client.login(username=self.student.email, password="pw")
        resp = self._post("not_a_real_event")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(AssessmentProctoringEvent.objects.count(), 0)


class AssessmentAttemptAutosaveTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from django.contrib.auth.models import Permission

        cls.year = AcademicYear.objects.create(
            label="2026 AT", start_date=datetime.date(2026, 1, 1),
            end_date=datetime.date(2026, 12, 31), status="ACTIVE",
        )
        cls.section = Section.objects.create(academic_year=cls.year, name="AT - A", grade_level=9)
        cls.subject = Subject.objects.create(academic_year=cls.year, name="Math", grade_level=9)
        cls.teacher = User.objects.create_user(email="at_teacher@tass.local", password="pw")
        cls.vc = VirtualClassroom.objects.create(
            academic_year=cls.year, section=cls.section, subject=cls.subject, teacher=cls.teacher
        )
        cls.student, cls.profile = _student_user("at_student", cls.year, 31)
        cls.outsider, _ = _student_user("at_outsider", cls.year, 32)
        for user in (cls.student, cls.outsider, cls.teacher):
            user.status = User.Status.ACTIVE
            user.save(update_fields=["status", "is_active"])
        VirtualClassroomEnrollment.objects.create(virtual_classroom=cls.vc, student=cls.profile)
        cls.assessment = Assessment.objects.create(
            subject=cls.subject, academic_year=cls.year, created_by=cls.teacher,
            title="Timed Quiz", assessment_method=Assessment.METHOD_QUIZ,
            assessment_type=Assessment.TYPE_WRITTEN_ORAL,
            status=Assessment.STATUS_ACTIVE,
            available_at=timezone.now() - datetime.timedelta(minutes=1),
            submission_deadline=timezone.now() + datetime.timedelta(days=1),
        )
        cls.assignment = AssessmentAssignment.objects.create(
            assessment=cls.assessment, virtual_classroom=cls.vc, assigned_by=cls.teacher
        )
        cls.part = AssessmentPart.objects.create(
            assessment=cls.assessment,
            question_type=AssessmentPart.TYPE_MULTIPLE_CHOICE,
            order=1,
            items={"item_1": {"question": "Pick A", "choices": ["A", "B"], "correct_answer": "A", "point": 1}},
        )
        cls.student.user_permissions.add(
            Permission.objects.get(codename="complete_assessment_custom"),
            Permission.objects.get(codename="view_assessment_custom"),
        )
        cls.teacher.user_permissions.add(
            Permission.objects.get(codename="create_assessment_custom")
        )

    def test_teacher_can_hold_release_until_opening_it_later(self):
        payload = {
            "virtual_classroom_id": self.vc.pk,
            "title": "Held Quiz",
            "type": "Quiz",
            "openDate": (timezone.now() - datetime.timedelta(minutes=1)).isoformat(),
            "deadline": (timezone.now() + datetime.timedelta(days=1)).isoformat(),
            "autoRelease": False,
            "questions": [{"type": "mc", "text": "Question?", "options": ["A", "B"], "correct": 0}],
        }
        self.client.force_login(self.teacher)
        created = self.client.post(
            reverse("api_assessments"), data=json.dumps(payload), content_type="application/json"
        )
        self.assertEqual(created.status_code, 200, created.content.decode())
        assessment = Assessment.objects.get(pk=created.json()["assessment_id"])
        assignment = AssessmentAssignment.objects.get(assessment=assessment, virtual_classroom=self.vc)
        self.assertFalse(assessment.auto_release)

        self.client.force_login(self.student)
        held = self.client.get(
            reverse("assessments:assessment_submit", args=[assessment.pk]),
            {"assignment_id": assignment.pk, "format": "json"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(held.status_code, 403)

        payload.update({"assessment_id": assessment.pk, "autoRelease": True})
        self.client.force_login(self.teacher)
        released = self.client.post(
            reverse("api_assessments"), data=json.dumps(payload), content_type="application/json"
        )
        self.assertEqual(released.status_code, 200, released.content.decode())
        assessment.refresh_from_db()
        self.assertTrue(assessment.auto_release)

        self.client.force_login(self.student)
        opened = self.client.get(
            reverse("assessments:assessment_submit", args=[assessment.pk]),
            {"assignment_id": assignment.pk, "format": "json"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(opened.status_code, 200, opened.content.decode())

    def _open(self):
        self.client.force_login(self.student)
        return self.client.get(
            reverse("assessments:assessment_submit", args=[self.assessment.pk]),
            {"assignment_id": self.assignment.pk},
        )

    def _autosave(self, attempt, revision, answer, user=None):
        if user:
            self.client.force_login(user)
        return self.client.post(
            reverse("api_submission_autosave"),
            data=json.dumps({
                "assessment_id": self.assessment.pk,
                "assignment_id": self.assignment.pk,
                "attempt_id": attempt.pk,
                "revision": revision,
                "answers": {"part_{}__item_1".format(self.part.pk): answer},
            }),
            content_type="application/json",
        )

    def test_builder_images_are_saved_and_returned_to_the_student_assessment(self):
        image = (
            "data:image/png;base64,"
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADUlEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
        )
        payload = {
            "virtual_classroom_id": self.vc.pk,
            "title": "Image Quiz",
            "type": "Quiz",
            "openDate": (timezone.now() - datetime.timedelta(minutes=1)).isoformat(),
            "deadline": (timezone.now() + datetime.timedelta(days=1)).isoformat(),
            "questions": [{
                "type": "mc",
                "text": "Which picture matches the question picture?",
                "points": 1,
                "media": {"kind": "image", "name": "question.png", "data": image},
                "options": ["", "Choice B"],
                "optImgs": {"A": image, "B": image},
                "correct": 0,
            }],
        }
        self.client.force_login(self.teacher)
        saved = self.client.post(
            reverse("api_assessments"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(saved.status_code, 200, saved.content.decode())
        self.assertTrue(saved.json()["ok"])

        assessment = Assessment.objects.get(pk=saved.json()["assessment_id"])
        assignment = AssessmentAssignment.objects.get(assessment=assessment, virtual_classroom=self.vc)
        part = assessment.parts.get()
        item = part.items["item_1"]
        self.assertEqual(item["image"], image)
        self.assertEqual(item["choice_images"], [image, image])
        self.assertEqual(item["choices"], ["Choice A", "Choice B"])

        self.client.force_login(self.student)
        opened = self.client.get(
            reverse("assessments:assessment_submit", args=[assessment.pk]),
            {"assignment_id": assignment.pk, "format": "json"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(opened.status_code, 200, opened.content.decode())
        question = opened.json()["parts"][0]["questions"][0]
        self.assertEqual(question["image"], image)
        self.assertEqual(question["choice_images"], [image, image])
        html_opened = self.client.get(
            reverse("assessments:assessment_submit", args=[assessment.pk]),
            {"assignment_id": assignment.pk},
        )
        self.assertContains(html_opened, '<img src="{}"'.format(image))

    def test_builder_audio_and_video_are_saved_and_rendered_for_students(self):
        audio = "data:audio/wav;base64," + base64.b64encode(b"tiny audio sample").decode("ascii")
        video = "data:video/mp4;base64," + base64.b64encode(b"tiny video sample").decode("ascii")
        payload = {
            "virtual_classroom_id": self.vc.pk,
            "title": "Media Quiz",
            "type": "Quiz",
            "openDate": (timezone.now() - datetime.timedelta(minutes=1)).isoformat(),
            "deadline": (timezone.now() + datetime.timedelta(days=1)).isoformat(),
            "questions": [
                {"type": "mc", "text": "Listen to the clip.", "media": {"kind": "audio", "name": "prompt.wav", "data": audio}, "options": ["A", "B"], "correct": 0},
                {"type": "mc", "text": "Watch the clip.", "media": {"kind": "video", "name": "prompt.mp4", "data": video}, "options": ["A", "B"], "correct": 1},
            ],
        }
        self.client.force_login(self.teacher)
        saved = self.client.post(
            reverse("api_assessments"), data=json.dumps(payload), content_type="application/json"
        )
        self.assertEqual(saved.status_code, 200, saved.content.decode())
        assessment = Assessment.objects.get(pk=saved.json()["assessment_id"])
        assignment = AssessmentAssignment.objects.get(assessment=assessment, virtual_classroom=self.vc)
        items = assessment.parts.get().items
        self.assertEqual(items["item_1"]["media"], {"kind": "audio", "name": "prompt.wav", "data": audio})
        self.assertEqual(items["item_2"]["media"], {"kind": "video", "name": "prompt.mp4", "data": video})

        self.client.force_login(self.student)
        opened = self.client.get(
            reverse("assessments:assessment_submit", args=[assessment.pk]),
            {"assignment_id": assignment.pk},
        )
        self.assertEqual(opened.status_code, 200, opened.content.decode())
        self.assertContains(opened, '<audio controls')
        self.assertContains(opened, '<video controls')
        self.assertContains(opened, '<source src="{}"'.format(audio))
        self.assertContains(opened, '<source src="{}"'.format(video))

    def test_student_assessment_payload_includes_questions_from_every_part(self):
        second_part = AssessmentPart.objects.create(
            assessment=self.assessment,
            question_type=AssessmentPart.TYPE_SHORT_ANSWER,
            order=2,
            question_text="Explain your answer",
            items={
                "item_1": {
                    "question": "What is the result?",
                    "accepted_answers": ["42"],
                    "point": 2,
                },
                "item_2": {
                    "question": "Why?",
                    "accepted_answers": ["Because"],
                    "point": 1,
                },
            },
        )
        self.client.force_login(self.student)
        opened = self.client.get(
            reverse("assessments:assessment_submit", args=[self.assessment.pk]),
            {"assignment_id": self.assignment.pk, "format": "json"},
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(opened.status_code, 200, opened.content.decode())
        payload = opened.json()
        self.assertEqual(len(payload["parts"]), 2)
        self.assertEqual(payload["parts"][0]["questions"][0]["question_text"], "Pick A")
        self.assertEqual(
            [question["fields"][0]["label"] for question in payload["parts"][1]["questions"]],
            ["What is the result?", "Why?"],
        )
        self.assertEqual(payload["parts"][1]["question_text"], "Explain your answer")
        self.assertEqual(second_part.items["item_2"]["question"], "Why?")

    def test_future_assessment_direct_url_is_rejected_without_starting_attempt(self):
        self.assessment.available_at = timezone.now() + datetime.timedelta(hours=1)
        self.assessment.save(update_fields=["available_at"])
        response = self._open()
        self.assertEqual(response.status_code, 302)
        self.assertFalse(AssessmentAttempt.objects.exists())

    def test_autosave_is_versioned_and_does_not_create_a_submission(self):
        response = self._open()
        self.assertEqual(response.status_code, 200, response.content.decode())
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        self.assertGreater(attempt.expires_at, attempt.started_at)

        newer = self._autosave(attempt, 2, "B")
        older = self._autosave(attempt, 1, "A")
        self.assertEqual(newer.status_code, 200)
        self.assertEqual(older.status_code, 200)
        attempt.refresh_from_db()
        self.assertEqual(attempt.revision, 2)
        self.assertEqual(attempt.answers["part_{}__item_1".format(self.part.pk)], "B")
        self.assertFalse(Submission.objects.filter(assessment_assignment=self.assignment).exists())

    def test_student_can_submit_quiz_and_duplicate_submit_is_rejected(self):
        self.assessment.reveal_correct_answers = False
        self.assessment.save(update_fields=["reveal_correct_answers"])
        opened = self._open()
        self.assertEqual(opened.status_code, 200, opened.content.decode())
        attempt = AssessmentAttempt.objects.get(
            assignment=self.assignment, student=self.profile
        )
        url = reverse("assessments:assessment_submit", args=[self.assessment.pk])
        payload = {
            "attempt_id": attempt.pk,
            "answers": {"part_{}__item_1".format(self.part.pk): "A"},
        }
        submitted = self.client.post(
            url + "?assignment_id={}&format=json".format(self.assignment.pk),
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(submitted.status_code, 200, submitted.content.decode())
        self.assertTrue(submitted.json()["submitted"])
        submission = Submission.objects.get(
            assessment_assignment=self.assignment, student=self.profile
        )
        response = SubmissionResponse.objects.get(submission=submission, part=self.part)
        self.assertEqual(response.response_data["item_1"], "A")
        self.assertEqual(submission.total_score, 1)
        attempt.refresh_from_db()
        self.assertIsNotNone(attempt.submitted_at)
        result_page = self.client.get(
            reverse("assessments:assessment_result", args=[self.assessment.pk])
        )
        self.assertEqual(result_page.status_code, 200)
        self.assertContains(result_page, "Review your answers")
        self.assertContains(result_page, "Your answer")
        self.assertContains(result_page, "Passed")
        self.assertContains(result_page, "chosen to keep correct responses hidden")
        self.assertNotContains(result_page, "Correct answer")

        duplicate = self.client.post(
            url + "?assignment_id={}&format=json".format(self.assignment.pk),
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(Submission.objects.filter(assessment_assignment=self.assignment).count(), 1)

    @override_settings(STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    })
    def test_written_submission_accepts_configured_file_and_link(self):
        self.assessment.allow_submission_attachments = True
        self.assessment.allow_submission_links = True
        self.assessment.accepted_file_format = ".pdf"
        self.assessment.save(update_fields=[
            "allow_submission_attachments", "allow_submission_links", "accepted_file_format"
        ])
        essay = AssessmentPart.objects.create(
            assessment=self.assessment,
            question_type=AssessmentPart.TYPE_ESSAY,
            order=2,
            items={"item_1": {"question": "Explain your method.", "point": 5}},
        )
        opened = self._open()
        self.assertEqual(opened.status_code, 200)
        self.assertContains(opened, 'name="submission_file"')
        self.assertContains(opened, 'accept=".pdf"')
        self.assertContains(opened, 'name="submission_link"')
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        response = self.client.post(
            reverse("assessments:assessment_submit", args=[self.assessment.pk]),
            {
                "assignment_id": self.assignment.pk,
                "attempt_id": attempt.pk,
                "part_{}__item_1".format(self.part.pk): "A",
                "part_{}__item_1".format(essay.pk): "I compared the two values.",
                "submission_link": "https://example.edu/work/123",
                "submission_file": SimpleUploadedFile("work.pdf", b"student work", content_type="application/pdf"),
            },
        )
        self.assertEqual(response.status_code, 302)
        submission = Submission.objects.get(assessment_assignment=self.assignment, student=self.profile)
        self.assertEqual(submission.submission_link, "https://example.edu/work/123")
        self.assertTrue(submission.attached_file.name.endswith("work.pdf"))

    @override_settings(STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    })
    def test_all_subjective_part_types_allow_configured_file_and_link_submissions(self):
        self.client.force_login(self.student)
        for offset, part_type in enumerate((
            AssessmentPart.TYPE_ESSAY,
            AssessmentPart.TYPE_POSITION_PAPER,
            AssessmentPart.TYPE_CASE_STUDY,
            AssessmentPart.TYPE_NARRATIVE_REPORT,
        ), start=1):
            with self.subTest(part_type=part_type):
                assessment = Assessment.objects.create(
                    subject=self.subject,
                    academic_year=self.year,
                    created_by=self.teacher,
                    title="Written Work {}".format(offset),
                    assessment_method=Assessment.METHOD_ASSIGNMENT,
                    assessment_type=Assessment.TYPE_PRODUCT_PERFORMANCE,
                    status=Assessment.STATUS_ACTIVE,
                    available_at=timezone.now() - datetime.timedelta(minutes=1),
                    submission_deadline=timezone.now() + datetime.timedelta(days=1),
                    allow_submission_attachments=True,
                    accepted_file_format=".pdf",
                    allow_submission_links=True,
                )
                assignment = AssessmentAssignment.objects.create(
                    assessment=assessment,
                    virtual_classroom=self.vc,
                    assigned_by=self.teacher,
                )
                part = AssessmentPart.objects.create(
                    assessment=assessment,
                    question_type=part_type,
                    order=1,
                    items={"item_1": {"question": "Submit your written work.", "point": 5}},
                )
                opened = self.client.get(
                    reverse("assessments:assessment_submit", args=[assessment.pk]),
                    {"assignment_id": assignment.pk},
                )
                self.assertEqual(opened.status_code, 200, opened.content.decode())
                self.assertContains(opened, 'name="submission_file"')
                self.assertContains(opened, 'name="submission_link"')
                attempt = AssessmentAttempt.objects.get(assignment=assignment, student=self.profile)
                submitted = self.client.post(
                    reverse("assessments:assessment_submit", args=[assessment.pk]),
                    {
                        "assignment_id": assignment.pk,
                        "attempt_id": attempt.pk,
                        "part_{}__item_1".format(part.pk): "My written response.",
                        "submission_link": "https://example.edu/work/{}".format(offset),
                        "submission_file": SimpleUploadedFile(
                            "work-{}.pdf".format(offset), b"written work", content_type="application/pdf"
                        ),
                    },
                )
                self.assertEqual(submitted.status_code, 302)
                saved = Submission.objects.get(assessment_assignment=assignment, student=self.profile)
                self.assertTrue(saved.attached_file.name.endswith("work-{}.pdf".format(offset)))
                self.assertEqual(saved.submission_link, "https://example.edu/work/{}".format(offset))

    def test_matching_type_renders_pairs_and_grades_student_connections(self):
        matching = AssessmentPart.objects.create(
            assessment=self.assessment,
            question_type=AssessmentPart.TYPE_MATCHING,
            order=2,
            items={"item_1": {
                "question": "Match each letter to its partner.",
                "premises": ["M", "A", "T"],
                "targets": ["N", "A", "M"],
                "correct_matches": {"M": "N", "A": "A", "T": "M"},
                "point": 3,
            }},
        )
        opened = self._open()
        self.assertEqual(opened.status_code, 200)
        self.assertContains(opened, 'data-premise="M"')
        self.assertContains(opened, 'data-match-question="Match each letter to its partner."')
        self.assertContains(opened, "matching-question-board")
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        response = self.client.post(
            reverse("assessments:assessment_submit", args=[self.assessment.pk]),
            {
                "assignment_id": self.assignment.pk,
                "attempt_id": attempt.pk,
                "part_{}__item_1".format(self.part.pk): "A",
                "part_{}__item_1_match_0".format(matching.pk): "N",
                "part_{}__item_1_match_1".format(matching.pk): "A",
                "part_{}__item_1_match_2".format(matching.pk): "M",
            },
        )
        self.assertEqual(response.status_code, 302)
        submission = Submission.objects.get(assessment_assignment=self.assignment, student=self.profile)
        matching_response = SubmissionResponse.objects.get(submission=submission, part=matching)
        self.assertEqual(matching_response.response_data["item_1"], {"M": "N", "A": "A", "T": "M"})
        self.assertEqual(matching_response.score, Decimal("3"))
        self.assertEqual(submission.total_score, Decimal("4"))

    def test_disabled_submission_options_and_unaccepted_extensions_are_rejected(self):
        essay = AssessmentPart.objects.create(
            assessment=self.assessment,
            question_type=AssessmentPart.TYPE_ESSAY,
            order=2,
            items={"item_1": {"question": "Explain your method.", "point": 5}},
        )
        opened = self._open()
        self.assertEqual(opened.status_code, 200)
        self.assertNotContains(opened, 'name="submission_file"')
        self.assertNotContains(opened, 'name="submission_link"')
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        url = reverse("assessments:assessment_submit", args=[self.assessment.pk])
        answers = {
            "attempt_id": attempt.pk,
            "part_{}__item_1".format(self.part.pk): "A",
            "part_{}__item_1".format(essay.pk): "My work",
        }

        file_denied = self.client.post(
            url + "?assignment_id={}".format(self.assignment.pk),
            {**answers, "submission_file": SimpleUploadedFile("work.pdf", b"work")},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(file_denied.status_code, 400)
        self.assertIn("does not accept file attachments", file_denied.json()["message"])

        link_denied = self.client.post(
            url + "?assignment_id={}".format(self.assignment.pk),
            {**answers, "submission_link": "https://example.edu/work"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(link_denied.status_code, 400)
        self.assertIn("does not accept links", link_denied.json()["message"])

        self.assessment.allow_submission_attachments = True
        self.assessment.accepted_file_format = ".pdf"
        self.assessment.save(update_fields=["allow_submission_attachments", "accepted_file_format"])
        wrong_extension = self.client.post(
            url + "?assignment_id={}".format(self.assignment.pk),
            {**answers, "submission_file": SimpleUploadedFile("work.txt", b"work")},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(wrong_extension.status_code, 400)
        self.assertIn("accepted format", wrong_extension.json()["message"])

    def test_expired_timer_submits_saved_partial_answers(self):
        opened = self._open()
        self.assertEqual(opened.status_code, 200)
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        attempt.expires_at = timezone.now() - datetime.timedelta(seconds=1)
        attempt.answers = {}
        attempt.save(update_fields=["expires_at", "answers"])
        response = self.client.post(
            reverse("assessments:assessment_submit", args=[self.assessment.pk])
            + "?assignment_id={}&format=json".format(self.assignment.pk),
            data=json.dumps({
                "attempt_id": attempt.pk,
                "answers": {},
                "auto_submit": True,
            }),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content.decode())
        self.assertTrue(response.json()["submitted"])
        submission = Submission.objects.get(
            assessment_assignment=self.assignment, student=self.profile
        )
        self.assertEqual(
            SubmissionResponse.objects.get(submission=submission, part=self.part).response_data,
            {"item_1": ""},
        )

    def test_html_timer_auto_submits_saved_partial_answers(self):
        opened = self._open()
        self.assertEqual(opened.status_code, 200)
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        attempt.expires_at = timezone.now() - datetime.timedelta(seconds=1)
        attempt.answers = {}
        attempt.save(update_fields=["expires_at", "answers"])
        response = self.client.post(
            reverse("assessments:assessment_submit", args=[self.assessment.pk]),
            {
                "assignment_id": self.assignment.pk,
                "attempt_id": attempt.pk,
                "auto_submit": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Submission.objects.filter(
                assessment_assignment=self.assignment, student=self.profile
            ).exists()
        )

    def test_timer_can_submit_saved_answers_at_the_class_deadline(self):
        opened = self._open()
        self.assertEqual(opened.status_code, 200)
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        deadline = timezone.now() - datetime.timedelta(seconds=2)
        attempt.started_at = deadline - datetime.timedelta(minutes=1)
        attempt.expires_at = deadline
        attempt.answers = {"part_{}__item_1".format(self.part.pk): "A"}
        attempt.save(update_fields=["started_at", "expires_at", "answers"])
        self.assessment.submission_deadline = deadline
        self.assessment.save(update_fields=["submission_deadline"])

        response = self.client.post(
            reverse("assessments:assessment_submit", args=[self.assessment.pk])
            + "?assignment_id={}&format=json".format(self.assignment.pk),
            data=json.dumps({
                "attempt_id": attempt.pk,
                "answers": {},
                "auto_submit": True,
            }),
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content.decode())
        submission = Submission.objects.get(
            assessment_assignment=self.assignment, student=self.profile
        )
        self.assertEqual(
            SubmissionResponse.objects.get(submission=submission, part=self.part).response_data,
            {"item_1": "A"},
        )

    def test_refresh_resumes_the_same_clock_instead_of_starting_a_new_attempt(self):
        first = self._open()
        self.assertEqual(first.status_code, 200)
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        attempt.expires_at = timezone.now() - datetime.timedelta(seconds=1)
        expired_at = attempt.expires_at
        attempt.save(update_fields=["expires_at"])

        refreshed = self._open()
        attempt.refresh_from_db()
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(AssessmentAttempt.objects.filter(assignment=self.assignment, student=self.profile).count(), 1)
        self.assertEqual(attempt.expires_at, expired_at)
        self.assertEqual(refreshed.context["remaining_seconds"], 0)

    def test_configured_time_limit_controls_server_attempt_expiry(self):
        self.assessment.time_limit_minutes = 15
        self.assessment.save(update_fields=["time_limit_minutes"])
        response = self._open()
        self.assertEqual(response.status_code, 200)
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        self.assertEqual(
            attempt.expires_at - attempt.started_at,
            datetime.timedelta(minutes=15),
        )

    def test_autosave_rejects_another_students_attempt_and_unknown_question(self):
        self._open()
        attempt = AssessmentAttempt.objects.get(assignment=self.assignment, student=self.profile)
        denied = self._autosave(attempt, 1, "A", user=self.outsider)
        self.assertEqual(denied.status_code, 404)

        self.client.force_login(self.student)
        response = self.client.post(
            reverse("api_submission_autosave"),
            data=json.dumps({
                "assessment_id": self.assessment.pk,
                "assignment_id": self.assignment.pk,
                "attempt_id": attempt.pk,
                "revision": 1,
                "answers": {"part_999__not_a_question": "A"},
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

class _GradedAssessmentFixture(TestCase):
    """Shared fixture: a classroom with one objectively-graded submission."""

    @classmethod
    def setUpTestData(cls):
        cls.year = AcademicYear.objects.create(
            label="2026 PA",
            start_date=datetime.date(2026, 1, 1),
            end_date=datetime.date(2026, 12, 31),
            status="ACTIVE",
        )
        cls.structure = AcademicStructureVersion.objects.create(
            academic_year=cls.year,
            grading_period_type=AcademicStructureVersion.QUARTER,
        )
        cls.section = Section.objects.create(
            academic_year=cls.year, name="PA - A", grade_level=9
        )
        cls.subject = Subject.objects.create(
            academic_year=cls.year, name="Math", grade_level=9
        )
        cls.admin = User.objects.create_superuser(email="ag_admin@tass.local", password="pw")
        cls.admin.status = User.Status.ACTIVE
        cls.admin.save()
        cls.teacher = User.objects.create_user(email="ag_teacher@tass.local", password="pw")
        cls.vc = VirtualClassroom.objects.create(
            academic_year=cls.year,
            section=cls.section,
            subject=cls.subject,
            teacher=cls.teacher,
        )
        student_user = User.objects.create_user(email="ag_student@tass.local", password="pw")
        cls.student = StudentProfile.objects.create(
            user=student_user,
            lrn="LRN-2026-9001",
            first_name="Liza",
            last_name="Cruz",
            birthdate=datetime.date(2009, 1, 1),
            sex="F",
        )
        VirtualClassroomEnrollment.objects.create(virtual_classroom=cls.vc, student=cls.student)

        cls.assessment = Assessment.objects.create(
            subject=cls.subject,
            academic_year=cls.year,
            created_by=cls.teacher,
            title="Quiz 1",
            assessment_method=Assessment.METHOD_EXAMINATION,
            assessment_type=Assessment.TYPE_SUMMATIVE_TEST,
            status=Assessment.STATUS_ACTIVE,
            submission_deadline=timezone.now() + datetime.timedelta(days=3),
        )
        cls.assignment = AssessmentAssignment.objects.create(
            assessment=cls.assessment, virtual_classroom=cls.vc, assigned_by=cls.teacher
        )
        cls.part = AssessmentPart.objects.create(
            assessment=cls.assessment,
            question_type=AssessmentPart.TYPE_IDENTIFICATION,
            order=1,
            items={
                "item_1": {
                    "question": "Capital of France?",
                    "accepted_answers": ["Paris"],
                    "point": 5,
                }
            },
        )
        cls.submission = Submission.objects.create(
            assessment_assignment=cls.assignment, student=cls.student
        )
        cls.response = SubmissionResponse.objects.create(
            submission=cls.submission, part=cls.part, response_data={"item_1": "Paris"}
        )

    def setUp(self):
        self.client.force_login(self.admin)


class AutoGradeSubmissionTests(_GradedAssessmentFixture):
    def test_numeric_answer_respects_configured_tolerance(self):
        item = {"correct_answer": "10", "tolerance": 0.25}
        self.assertTrue(SubmissionResponse._item_is_correct(item, Decimal("10.2")))
        self.assertFalse(SubmissionResponse._item_is_correct(item, Decimal("10.3")))
        self.assertFalse(SubmissionResponse._item_is_correct(item, "not a number"))

    def test_auto_grade_scores_objective_response(self):
        res = self.client.post(
            reverse(
                "assessments:auto_grade_submission",
                args=[self.assessment.pk, self.submission.pk],
            )
        )
        self.assertEqual(res.status_code, 302)
        self.response.refresh_from_db()
        self.assertEqual(self.response.score, Decimal("5"))
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.total_score, Decimal("5"))
        self.assertEqual(self.submission.grading_status, Submission.GRADING_COMPLETE)

    def test_wrong_answer_scores_zero(self):
        self.response.response_data = {"item_1": "London"}
        self.response.save()
        self.client.post(
            reverse(
                "assessments:auto_grade_submission",
                args=[self.assessment.pk, self.submission.pk],
            )
        )
        self.response.refresh_from_db()
        self.assertEqual(self.response.score, Decimal("0"))


class ComputeGradesTests(_GradedAssessmentFixture):
    def test_compute_grades_creates_student_grade(self):
        formula = GradingFormula.objects.create(
            virtual_classroom=self.vc, structure_version=self.structure
        )
        GradingComponent.objects.create(
            formula=formula,
            component_type=Assessment.TYPE_SUMMATIVE_TEST,
            weight_percentage=100,
        )
        self.submission.total_score = Decimal("5")
        self.submission.grading_status = Submission.GRADING_COMPLETE
        self.submission.save()

        res = self.client.post(
            reverse("assessments:compute_grades", args=[self.vc.pk])
        )
        self.assertEqual(res.status_code, 302)
        grade = StudentGrade.objects.get(student=self.student, subject=self.subject)
        self.assertEqual(grade.grade_value, Decimal("100.00"))
