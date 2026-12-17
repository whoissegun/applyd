from __future__ import annotations

import unittest

from applyd.apply.deterministic_questions import resolve_question, resolve_text_question
from applyd.apply.tools import dispatch

PROFILE = {
    "address_city": "Ottawa", "address_region": "Ontario", "address_country": "Canada",
    "address_country_code": "CA", "citizenships": ["GH"],
    "export_control": {"us_person": False, "classification": "foreign_person"},
    "employment_preferences": {"willing_to_relocate": True, "willing_to_work_onsite": True},
    "work_authorization": {
        "CA": {"authorized": True, "requires_sponsorship": False},
        "US": {"authorized": False, "requires_sponsorship": True},
    },
}
YES_NO = {"y": "Yes", "n": "No"}
CLAY_Q = ("This role can be based in either NYC or SF. Are you located in one of these cities, "
          "open to relocating, or seeking a fully remote option?")
CLAY_O = {"a": "I live in / am willing to relocate to NY", "b": "I live in / am willing to relocate to SF",
          "c": "I'd need to be fully remote"}


class FormRules1211Tests(unittest.TestCase):
    def test_deemed_export_not_affected_for_unsanctioned_citizenship(self) -> None:
        q = "Does the deemed export rule affect your employment by Example Corp?"
        self.assertEqual(resolve_question(q, PROFILE, YES_NO).choice, "n")

    def test_deemed_export_review_for_restricted_citizenship(self) -> None:
        profile = {**PROFILE, "citizenships": ["IR"]}
        q = "Does the deemed export rule affect your employment by Example Corp?"
        self.assertNotEqual(resolve_question(q, profile, YES_NO).choice, "n")

    def test_based_in_other_country_city_is_no(self) -> None:
        self.assertEqual(resolve_question("Are you currently based in Pittsburgh?", PROFILE, YES_NO).choice, "n")

    def test_any_local_place_in_list_is_yes(self) -> None:
        self.assertEqual(resolve_question("Are you based in Toronto or Ottawa?", PROFILE, YES_NO).choice, "y")

    def test_unknown_place_stays_in_review(self) -> None:
        self.assertNotIn(resolve_question("Are you currently based in Kanata?", PROFILE, YES_NO).choice, {"y", "n"})

    def test_timezone_select_and_text(self) -> None:
        options = {"a": "Pacific (PT)", "b": "Central (CT)", "c": "Eastern (ET)"}
        q = "Which timezone are you currently located in?"
        self.assertEqual(resolve_question(q, PROFILE, options).choice, "c")
        self.assertEqual(resolve_text_question(q, PROFILE).value, "Eastern Time (ET)")

    def test_dc_posting_is_us_for_authorization(self) -> None:
        q = "Are you legally authorized to work in the country for which you are applying?"
        self.assertEqual(resolve_question(q, PROFILE, YES_NO, job_locations=["Washington, D.C."]).choice, "n")

    def test_city_relocation_prefers_posting_city(self) -> None:
        self.assertEqual(resolve_question(CLAY_Q, PROFILE, CLAY_O, job_locations=["San Francisco, CA"]).choice, "b")
        self.assertEqual(resolve_question(CLAY_Q, PROFILE, CLAY_O).choice, "a")

    def test_city_relocation_not_taken_when_unwilling(self) -> None:
        profile = {**PROFILE, "employment_preferences": {"willing_to_relocate": False}}
        self.assertNotIn(resolve_question(CLAY_Q, profile, CLAY_O).choice, {"a", "b"})

    def test_dispatch_missing_argument_is_tool_error(self) -> None:
        result = dispatch(None, "fill", {"ref": "r1"}, test_mode=True)
        self.assertTrue(result.startswith("error:"))
        self.assertIn("value", result)


if __name__ == "__main__":
    unittest.main()
