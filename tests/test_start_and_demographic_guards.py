from __future__ import annotations

import unittest
from datetime import date, timedelta

from applyd.apply.deterministic_questions import (
    bind_age_option, profile_age, resolve_text_question,
)
from applyd.apply.tools import _unstated_demographic_guard

PROFILE = {
    "expected_grad_date": "2027-04",
    "earliest_start_date": "immediately",
    "work_authorization": [
        {"country": "UK", "authorized": False, "requires_sponsorship": True},
    ],
    "demographics": {"gender": "Prefer not to say"},
}


class StartQuestionTests(unittest.TestCase):
    def test_how_quickly_can_you_start_anchors_on_graduation(self) -> None:
        answer = resolve_text_question("How quickly can you start?", PROFILE)
        self.assertIsNotNone(answer)
        self.assertEqual(answer.predicate, "start_availability")
        self.assertIn("April 2027", answer.value)
        self.assertNotIn("mmediately", answer.value)


class UnstatedDemographicGuardTests(unittest.TestCase):
    def test_refuses_invented_age_range(self) -> None:
        self.assertIsNotNone(_unstated_demographic_guard(
            "r20", "what is your age range?", "22 29", PROFILE))

    def test_allows_decline_option(self) -> None:
        self.assertIsNone(_unstated_demographic_guard(
            "r9", "what is your age range?", "prefer not to say", PROFILE))

    def test_age_from_date_of_birth_allows_only_matching_bracket(self) -> None:
        born = date.today().replace(year=date.today().year - 21) - timedelta(days=1)
        profile = {**PROFILE, "date_of_birth": born.isoformat()}
        self.assertIsNone(_unstated_demographic_guard(
            "r19", "what is your age range?", "18 21", profile))
        self.assertIsNotNone(_unstated_demographic_guard(
            "r20", "what is your age range?", "22 29", profile))


class AgeBracketTests(unittest.TestCase):
    def test_brackets_bind_from_age(self) -> None:
        options = {"a": "17 or younger", "b": "18-21", "c": "22-29", "d": "60 or older"}
        self.assertEqual(bind_age_option(options, 21), "b")
        self.assertEqual(bind_age_option(options, 17), "a")
        self.assertEqual(bind_age_option(options, 64), "d")
        self.assertEqual(bind_age_option({"a": "Under 18", "b": "18 - 24"}, 17), "a")
        self.assertEqual(bind_age_option({"a": "21+", "b": "Under 21"}, 21), "a")

    def test_overlapping_brackets_are_ambiguous(self) -> None:
        self.assertIsNone(bind_age_option({"a": "18-21", "b": "21-25"}, 21))

    def test_profile_age_counts_birthdays(self) -> None:
        self.assertEqual(profile_age({"date_of_birth": "2004-06-15"}, date(2025, 6, 14)), 20)
        self.assertEqual(profile_age({"date_of_birth": "2004-06-15"}, date(2025, 6, 15)), 21)
        self.assertIsNone(profile_age({}))

    def test_ignores_unrelated_questions(self) -> None:
        self.assertIsNone(_unstated_demographic_guard(
            "r3", "are you happy with 3 days a week in the office?", "yes", PROFILE))


if __name__ == "__main__":
    unittest.main()
