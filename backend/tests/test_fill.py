import unittest

from backend.services.field_mapper import _is_local_endpoint, validate_suggestions


class LLMFieldMappingValidationTests(unittest.TestCase):
    def setUp(self):
        self.fields = [
            {"index": 0, "label": "Applicant name", "tag": "input"},
            {"index": 1, "label": "Why do you want this role?", "tag": "textarea"},
            {"index": 2, "label": "Gender", "tag": "select", "options": []},
            {
                "index": 3,
                "label": "Country",
                "tag": "select",
                "options": [{"label": "Canada", "value": "ca"}],
            },
        ]

    def test_accepts_answers_grounded_in_resume_evidence(self):
        answers = validate_suggestions(
            self.fields,
            [
                {"index": 0, "value": "Akhila Sistla", "evidence": "Name: Akhila Sistla"},
                {"index": 1, "value": "I want this role", "evidence": "Name: Akhila Sistla"},
            ],
            "Name: Akhila Sistla",
        )
        self.assertEqual(answers, {0: "Akhila Sistla"})

    def test_rejects_unsupported_and_sensitive_answers(self):
        answers = validate_suggestions(
            self.fields,
            [
                {"index": 0, "value": "Former manager", "evidence": "Name: Akhila Sistla"},
                {"index": 2, "value": "Woman", "evidence": "Gender: Woman"},
                {"index": 3, "value": "United States", "evidence": "Country: United States"},
                {"index": 99, "value": "Akhila", "evidence": "Name: Akhila"},
            ],
            "Name: Akhila Sistla\nGender: Woman\nCountry: United States",
        )
        self.assertEqual(answers, {})

    def test_accepts_only_local_llm_endpoints(self):
        self.assertTrue(_is_local_endpoint("http://127.0.0.1:11434"))
        self.assertFalse(_is_local_endpoint("http://localhost:11434"))
        self.assertFalse(_is_local_endpoint("https://api.example.com"))
        self.assertFalse(_is_local_endpoint("http://192.168.1.5:11434"))


if __name__ == "__main__":
    unittest.main()
