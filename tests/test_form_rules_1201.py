from __future__ import annotations

import unittest

from applyd.apply.deterministic_questions import resolve_question
from applyd.apply.option_semantics import open_ended_covers

PROFILE = {
    "expected_grad_date": "2027-04",
    "employment_preferences": {"willing_to_relocate": True, "willing_to_work_onsite": True},
    "resume_facts": {"experience": [
        {"company": "A", "title": "Software Developer Intern"},
        {"company": "B", "title": "Machine Learning Engineer Intern"},
    ]},
}
YES_NO = {"y": "Yes", "n": "No"}


class OpenEndedGraduationTests(unittest.TestCase):
    def test_before_label_covers_earlier_graduation(self) -> None:
        self.assertTrue(open_ended_covers("Before September 2027", "2027-04"))
        self.assertFalse(open_ended_covers("Before April 2027", "2027-04"))
        self.assertTrue(open_ended_covers("April 2027 or later", "2027-04"))
        self.assertFalse(open_ended_covers("After April 2027", "2027-04"))

    def test_graduation_question_binds_open_ended_option(self) -> None:
        options = {"o0": "Before September 2027", "o1": "December 2027 - August 2028",
                   "o3": "September 2029 or later"}
        answer = resolve_question(
            "Please select and confirm your anticipated graduation date *", PROFILE, options)
        self.assertEqual(answer.choice, "o0")


class InternshipCountTests(unittest.TestCase):
    def test_counts_resume_internships(self) -> None:
        q = "Have you previously completed at least 1 internship or have relevant full-time experience?"
        self.assertEqual(resolve_question(q, PROFILE, YES_NO).choice, "y")
        self.assertEqual(resolve_question("Have you completed at least 3 internships?", PROFILE, YES_NO).choice, "n")


class PreferredLocationTests(unittest.TestCase):
    def test_takes_postings_first_office(self) -> None:
        answer = resolve_question("Please select your top preferred location *", PROFILE,
                                  {"a": "Sunnyvale", "b": "San Francisco"},
                                  job_locations=["San Francisco, CA; Sunnyvale, CA"])
        self.assertEqual(answer.choice, "b")




class VerificationCompanyMatchTests(unittest.TestCase):
    def test_board_slug_with_suffix_matches_company_name(self) -> None:
        from applyd.apply.email_verify import _company_matches
        self.assertTrue(_company_matches("Security code for your application to DoorDash", "doordashusa"))
        self.assertFalse(_company_matches("Security code for your application to Stripe", "doordashusa"))


if __name__ == "__main__":
    unittest.main()
