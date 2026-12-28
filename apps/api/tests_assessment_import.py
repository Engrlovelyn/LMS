from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from docx import Document

from apps.accounts.models import User


class AssessmentImportApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser(
            email="assessment-import@test.local", password="TestPass123!"
        )

    def setUp(self):
        self.client.force_login(self.user)

    def test_csv_questions_are_parsed_and_grouped_for_builder(self):
        content = (
            "type,question,choice_a,choice_b,correct_answer,points\n"
            'mc,"Which is a mammal?",Shark,Whale,B,2\n'
            'tf,"Water freezes at 0 C.",,,True,1\n'
        ).encode("utf-8")
        upload = SimpleUploadedFile("questions.csv", content, content_type="text/csv")

        response = self.client.post(reverse("api_assessment_import"), {"file": upload})

        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["imported"], 2)
        self.assertEqual([part["qtype"] for part in body["parts"]], ["mc", "tf"])
        mc, tf = body["questions"]
        self.assertEqual(mc["text"], "Which is a mammal?")
        self.assertEqual(mc["options"], ["Shark", "Whale"])
        self.assertEqual(mc["correct"], 1)
        self.assertEqual(mc["points"], 2)
        self.assertIs(tf["tf"], True)

    def test_docx_questions_import_without_csv_template(self):
        document = Document()
        document.add_paragraph("1. Which animal is a mammal?")
        document.add_paragraph("A. Shark")
        document.add_paragraph("B. Whale")
        document.add_paragraph("Answer: B")
        document.add_paragraph("Points: 2")
        content = BytesIO()
        document.save(content)
        upload = SimpleUploadedFile(
            "questions.docx",
            content.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

        response = self.client.post(reverse("api_assessment_import"), {"file": upload})

        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["imported"], 1)
        self.assertEqual(body["questions"][0]["text"], "Which animal is a mammal?")
        self.assertEqual(body["questions"][0]["options"], ["Shark", "Whale"])
        self.assertEqual(body["questions"][0]["correct"], 1)
        self.assertEqual(body["questions"][0]["points"], 2)

    def test_invalid_question_file_returns_actionable_error(self):
        upload = SimpleUploadedFile(
            "questions.csv",
            b"type,question,choice_a,choice_b,correct_answer\nmc,Pick one,A,B,Z\n",
            content_type="text/csv",
        )

        response = self.client.post(reverse("api_assessment_import"), {"file": upload})

        self.assertEqual(response.status_code, 400)
        self.assertIn("Correct answer does not match a choice", response.json()["message"])

    def test_import_rejects_unsupported_extension(self):
        upload = SimpleUploadedFile("questions.txt", b"question", content_type="text/plain")

        response = self.client.post(reverse("api_assessment_import"), {"file": upload})

        self.assertEqual(response.status_code, 400)
        self.assertIn("Use CSV, XLSX, DOCX, or PDF", response.json()["message"])
