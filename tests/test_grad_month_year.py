from __future__ import annotations

import unittest

from applyd.apply.deterministic_questions import resolve_text_question

Q = "When do you graduate (or when did you graduate)? Month and year"


class GraduationMonthYearTests(unittest.TestCase):
    def test_month_and_year_from_structured_date(self) -> None:
        answer = resolve_text_question(Q, {"expected_grad_date": "2030-05"})
        self.assertEqual(answer.value, "May 2030")

    def test_missing_date_goes_to_review(self) -> None:
        answer = resolve_text_question(Q, {})
        self.assertEqual(answer.choice, "review")

    def test_day_precision_is_not_answered_here(self) -> None:
        answer = resolve_text_question("Graduation date month and year and day (MM/DD/YYYY)",
                                       {"expected_grad_date": "2030-05"})
        self.assertTrue(answer is None or answer.value != "May 2030")


if __name__ == "__main__":
    unittest.main()
