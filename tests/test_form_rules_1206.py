from __future__ import annotations

import unittest

from applyd.apply.deterministic_questions import resolve_question

PROFILE = {
    "degree": "Bachelor of Computer Science",
    "expected_grad_date": "2027-04",
    "education": {"degree": "Bachelor of Computer Science", "currently_student": True},
    "employment_preferences": {"willing_to_relocate": True, "willing_to_work_onsite": True},
    "address_city": "Ottawa", "address_region": "Ontario", "address_country": "Canada",
    "resume_facts": {"experience": [{"company": "A", "title": "Software Engineer Intern"}]},
}
YES_NO = {"y": "Yes", "n": "No"}


class FormRulesTests(unittest.TestCase):
    def test_preferred_office_location_picks_posting_office(self) -> None:
        q = ("Acme believes in-person work increases collaboration. As such, this opportunity "
             "requires you to work from one of Acme's offices at least 3 days per week. "
             "Please indicate your preferred Acme office location for this role.")
        answer = resolve_question(q, PROFILE, {"a": "Pittsburgh, PA", "b": "Dallas, TX", "c": "Mountain View, CA"},
                                  job_locations=["Dallas, TX"])
        self.assertEqual(answer.choice, "b")

    def test_willing_to_work_from_named_office(self) -> None:
        answer = resolve_question("Are you willing to work from the Toronto office?", PROFILE, YES_NO)
        self.assertEqual(answer.choice, "y")

    def test_degree_or_internship_alternative(self) -> None:
        q = ("Do you have, or expect to complete before your start date, a bachelor's degree in Computer "
             "Science or a related field, or equivalent practical experience (internships, co-ops, research)?")
        self.assertEqual(resolve_question(q, PROFILE, YES_NO).choice, "y")

    def test_degree_and_experience_conjunction_still_reviews(self) -> None:
        q = "Do you have a bachelor's degree and have 3+ years of experience?"
        self.assertNotEqual(resolve_question(q, PROFILE, YES_NO).choice, "y")

    def test_located_in_other_city_is_not_onsite_willingness(self) -> None:
        q = "Are you located in Toronto? This is an in-person/hybrid role"
        answer = resolve_question(q, PROFILE, YES_NO)
        self.assertEqual((answer.choice, answer.predicate), ("n", "current_location"))

    def test_located_in_home_city(self) -> None:
        self.assertEqual(resolve_question("Are you located in Ottawa? In-person role", PROFILE, YES_NO).choice, "y")

    def test_located_in_unknown_city_reviews(self) -> None:
        answer = resolve_question("Are you located in Kanata? This is an onsite role", PROFILE, YES_NO)
        self.assertNotIn(answer.choice, {"y", "n"})

    def test_located_in_known_other_city_is_no(self) -> None:
        answer = resolve_question("Are you located in Austin? This is an onsite role", PROFILE, YES_NO)
        self.assertEqual(answer.choice, "n")


if __name__ == "__main__":
    unittest.main()
